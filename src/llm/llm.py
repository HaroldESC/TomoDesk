import logging
from abc import ABC, abstractmethod
from typing import Dict, Generator, List

logger = logging.getLogger(__name__)

DEFAULT_TEMPERATURE = 0.8
DEFAULT_TIMEOUT = 60


class LLMError(Exception):
    """Raised when the LLM provider fails to generate a response."""


class LLMProvider(ABC):
    def __init__(self, max_requests_per_minute: int = 60):
        from src.llm.rate_limit import RateLimiter

        self._rate_limiter = (
            RateLimiter(max_requests_per_minute)
            if max_requests_per_minute and max_requests_per_minute > 0
            else None
        )

    def _throttle(self) -> None:
        """Wait for rate-limit capacity before issuing a request."""
        if self._rate_limiter:
            self._rate_limiter.wait()

    @abstractmethod
    def generate(self, messages: List[Dict[str, str]]) -> str:
        pass

    @abstractmethod
    def generate_stream(
        self, messages: List[Dict[str, str]]
    ) -> Generator[str, None, None]:
        pass

    @abstractmethod
    def is_available(self) -> bool:
        pass

    def close(self) -> None:
        """Libera recursos nativos si el proveedor los mantiene."""
        return None


class OllamaProvider(LLMProvider):
    @staticmethod
    def _ollama_response_error() -> tuple[type[BaseException], ...]:
        """Error type raised by the ollama client, imported on demand.

        Returns an empty tuple when the client is unavailable so the
        ``except`` clause never raises a NameError at import time.
        """
        try:
            import ollama

            return (ollama.ResponseError,)
        except Exception:
            return ()

    def __init__(
        self,
        model: str,
        endpoint: str = "http://localhost:11434",
        max_requests_per_minute: int = 60,
        temperature: float | None = DEFAULT_TEMPERATURE,
        num_ctx: int | None = None,
        timeout: float = DEFAULT_TIMEOUT,
    ):
        super().__init__(max_requests_per_minute)
        import ollama

        self.model = model
        self._endpoint = endpoint
        self.temperature = temperature
        self.num_ctx = num_ctx
        self._timeout = timeout
        try:
            self._client = ollama.Client(host=endpoint, timeout=timeout)
        except TypeError:
            # Compatibilidad con versiones antiguas del cliente sin timeout.
            self._client = ollama.Client(host=endpoint)

    def _request_options(self) -> dict:
        options: dict = {}
        if self.temperature is not None:
            options["temperature"] = self.temperature
        if self.num_ctx is not None:
            options["num_ctx"] = int(self.num_ctx)
        return options

    def _chat_kwargs(self, messages, *, stream: bool) -> dict:
        kwargs = {"model": self.model, "messages": messages, "stream": stream}
        options = self._request_options()
        if options:
            kwargs["options"] = options
        return kwargs

    def generate(self, messages: List[Dict[str, str]]) -> str:
        self._throttle()
        try:
            response = self._client.chat(**self._chat_kwargs(messages, stream=False))
            return response["message"]["content"]
        except self._ollama_response_error():
            logger.error("Ollama ResponseError while generating")
            raise LLMError("Could not reach Ollama. Is it running?")
        except ConnectionError:
            logger.error("Connection refused to Ollama at %s", self._endpoint)
            raise LLMError(f"Connection refused. Is Ollama running at {self._endpoint}?")
        except Exception:
            logger.exception("Unexpected error during LLM generate")
            raise LLMError("Unexpected error during LLM generate. Check logs.")

    def generate_stream(
        self, messages: List[Dict[str, str]]
    ) -> Generator[str, None, None]:
        self._throttle()
        try:
            stream = self._client.chat(
                **self._chat_kwargs(messages, stream=True)
            )
            for chunk in stream:
                yield chunk["message"]["content"]
        except self._ollama_response_error():
            logger.error("Ollama ResponseError during stream")
            raise LLMError("Could not reach Ollama. Is it running?")
        except ConnectionError:
            logger.error("Connection refused to Ollama during stream")
            raise LLMError(f"Connection refused. Is Ollama running at {self._endpoint}?")
        except Exception:
            logger.exception("Unexpected error during LLM stream")
            raise LLMError("Unexpected error during LLM stream. Check logs.")

    def is_available(self) -> bool:
        try:
            response = self._client.list()
            config_base = self.model.split(":")[0]
            for m in response.models:
                model_name = m.model.split(":")[0]
                if config_base == model_name:
                    return True
            return False
        except Exception:
            logger.warning("Failed to check Ollama availability", exc_info=True)
            return False


def normalize_openai_base_url(endpoint: str) -> str:
    """Anade ``/v1`` si el endpoint OpenAI-compatible no lo incluye."""
    base_url = endpoint.rstrip("/")
    if not base_url.endswith("/v1"):
        base_url += "/v1"
    return base_url


class OpenAICompatibleProvider(LLMProvider):
    def __init__(
        self,
        model: str,
        endpoint: str,
        api_key: str = None,
        max_requests_per_minute: int = 60,
        temperature: float | None = DEFAULT_TEMPERATURE,
        timeout: float = DEFAULT_TIMEOUT,
    ):
        try:
            from openai import OpenAI
        except ImportError:
            raise ImportError(
                "openai package is required for OpenAICompatibleProvider. "
                "Install it with: pip install openai"
            )
        super().__init__(max_requests_per_minute)
        self.model = model
        self.temperature = temperature
        self._timeout = timeout
        base_url = normalize_openai_base_url(endpoint)
        self.client = OpenAI(
            base_url=base_url,
            api_key=api_key or "not-needed",
            timeout=timeout,
        )
        logger.info(
            "OpenAICompatibleProvider initialized: %s (model: %s)",
            endpoint,
            model,
        )

    def _generation_kwargs(self) -> dict:
        kwargs = {}
        if self.temperature is not None:
            kwargs["temperature"] = self.temperature
        return kwargs

    def generate(self, messages: List[Dict[str, str]]) -> str:
        self._throttle()
        try:
            response = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                stream=False,
                timeout=self._timeout,
                **self._generation_kwargs(),
            )
            return response.choices[0].message.content or ""
        except Exception as e:
            logger.error(f"OpenAI-compatible provider error: {e}")
            raise LLMError(f"Could not reach the API. Check your endpoint. {e}")

    def generate_stream(self, messages: List[Dict[str, str]]) -> Generator[str, None, None]:
        self._throttle()
        try:
            stream = self.client.chat.completions.create(
                model=self.model,
                messages=messages,
                stream=True,
                timeout=self._timeout,
                **self._generation_kwargs(),
            )
            for chunk in stream:
                if chunk.choices[0].delta.content:
                    yield chunk.choices[0].delta.content
        except Exception as e:
            logger.error(f"OpenAI-compatible streaming error: {e}")
            raise LLMError(f"Streaming error: {e}")

    def is_available(self) -> bool:
        try:
            models = self.client.models.list()
            model_ids = [m.id for m in models.data]
            return self.model in model_ids
        except Exception:
            return False


def create_provider(config: Dict, api_key: str | None = None) -> LLMProvider:
    llm_config = config["llm"]
    provider_type = llm_config["provider"]
    max_requests_per_minute = llm_config.get("max_requests_per_minute", 60)
    temperature = llm_config.get("temperature", DEFAULT_TEMPERATURE)
    if temperature is not None:
        try:
            temperature = float(temperature)
        except (TypeError, ValueError):
            temperature = DEFAULT_TEMPERATURE
    timeout = llm_config.get("timeout", DEFAULT_TIMEOUT)
    try:
        timeout = float(timeout)
    except (TypeError, ValueError):
        timeout = DEFAULT_TIMEOUT
    if provider_type == "ollama":
        ollama_cfg = llm_config.get("ollama", {}) or {}
        return OllamaProvider(
            model=llm_config["model"],
            endpoint=llm_config["endpoint"],
            max_requests_per_minute=max_requests_per_minute,
            temperature=temperature,
            num_ctx=ollama_cfg.get("num_ctx"),
            timeout=timeout,
        )
    elif provider_type == "openai_compatible":
        endpoint = llm_config["endpoint"]
        from src.config.config import validate_llm_endpoint

        if not validate_llm_endpoint(endpoint):
            raise ValueError(f"Invalid LLM endpoint: {endpoint}")
        return OpenAICompatibleProvider(
            model=llm_config["model"],
            endpoint=endpoint,
            api_key=api_key or "not-needed",
            max_requests_per_minute=max_requests_per_minute,
            temperature=temperature,
            timeout=timeout,
        )
    elif provider_type == "llama_cpp":
        from src.config import paths
        from src.llm.llama_cpp import LlamaCppProvider

        llm_cpp = llm_config.get("llama_cpp", {}) or {}
        raw_path = llm_cpp.get("model_path") or "data/models/"
        model_path = paths.user_resolve(raw_path)
        n_ctx = llm_cpp.get("n_ctx", 4096)
        kwargs = {
            k: llm_cpp[k]
            for k in ("n_threads", "verbose")
            if k in llm_cpp
        }
        return LlamaCppProvider(
            model_path=model_path,
            n_ctx=n_ctx,
            max_requests_per_minute=max_requests_per_minute,
            temperature=temperature,
            **kwargs,
        )
    else:
        raise ValueError(f"Unknown LLM provider: {provider_type}")
