import logging
import threading

import pytest

from src.llm.provider_runtime import ProviderRuntime
from src.llm.provider_specs import (
    ProviderInfo,
    build_provider_info,
    effective_context_length,
    effective_model,
    effective_temperature,
    sanitize_endpoint,
)


class _FakeProvider:
    def __init__(self, name="fake", model="fake-model", available=True):
        self.name = name
        self.model = model
        self.available = available
        self.closed = False
        self.calls = []
        self.closed_event = threading.Event()

    def generate(self, messages):
        self.calls.append(("generate", messages))
        return f"{self.name}:{messages[-1]['content']}"

    def generate_stream(self, messages):
        self.calls.append(("stream", messages))
        yield self.name
        yield ":"
        yield messages[-1]["content"]

    def is_available(self):
        return self.available

    def close(self):
        self.closed = True
        self.closed_event.set()


def _config(provider="ollama", **extra):
    llm = {
        "provider": provider,
        "model": "model-a",
        "endpoint": "http://localhost:11434",
        "temperature": 0.8,
    }
    llm.update(extra)
    return {"llm": llm}


def test_describe_uses_effective_provider_metadata():
    config = _config(
        "llama_cpp",
        temperature=None,
        llama_cpp={
            "model_path": "data/models/Llama-3.2-1B-Instruct-Q4_K_M.gguf",
            "n_ctx": 2048,
        },
    )
    fake = _FakeProvider(name="local", model="Llama-3.2-1B-Instruct-Q4_K_M.gguf")
    runtime = ProviderRuntime(config, factory=lambda cfg, api_key=None: fake)
    info = runtime.describe()
    assert isinstance(info, ProviderInfo)
    assert info.kind == "llama_cpp"
    assert info.model == "Llama-3.2-1B-Instruct-Q4_K_M.gguf"
    assert info.endpoint is None
    assert info.temperature is None
    assert info.context_length == 2048
    assert info.available is None


def test_describe_sanitizes_endpoint_and_never_leaks_api_key(caplog):
    config = _config(
        "openai_compatible",
        endpoint="https://user:secret@api.example.com/v1?token=abc123#frag",
        model="gpt-test",
    )
    runtime = ProviderRuntime(
        config,
        api_key="sk-supersecretvalue1234567890",
        factory=lambda cfg, api_key=None: _FakeProvider(),
    )
    with caplog.at_level(logging.INFO, logger="src.llm.provider_runtime"):
        info = runtime.describe()
    assert info.endpoint == "https://api.example.com/v1"
    assert "secret" not in info.endpoint
    assert "abc123" not in info.endpoint
    assert "sk-supersecret" not in repr(info)
    assert "sk-supersecret" not in caplog.text


def test_swap_replaces_provider_and_closes_old_when_idle():
    created = []

    def factory(config, api_key=None):
        provider = _FakeProvider(
            name=config["llm"]["provider"],
            model=config["llm"].get("model", "m"),
        )
        created.append(provider)
        return provider

    config = _config("ollama", model="first")
    runtime = ProviderRuntime(config, factory=factory)
    old = runtime._provider
    new_config = _config("openai_compatible", model="second")
    info = runtime.swap(new_config, api_key="key")
    assert info.kind == "openai_compatible"
    assert info.model == "second"
    assert runtime._provider is not old
    assert old.closed is True
    assert runtime.generate([{"role": "user", "content": "hi"}]) == "openai_compatible:hi"


def test_inflight_stream_finishes_on_old_provider_after_swap():
    created = []

    def factory(config, api_key=None):
        provider = _FakeProvider(name=config["llm"]["provider"])
        created.append(provider)
        return provider

    runtime = ProviderRuntime(_config("ollama"), factory=factory)
    old = runtime._provider
    gen = runtime.generate_stream([{"role": "user", "content": "hi"}])
    assert next(gen) == "ollama"
    runtime.swap(_config("openai_compatible", model="new"))
    assert old.closed is False
    assert runtime.generate([{"role": "user", "content": "new"}]).startswith(
        "openai_compatible"
    )
    assert "".join(gen) == ":hi"
    assert old.closed is True


def test_failed_swap_keeps_previous_provider_active():
    config = _config("ollama")

    def factory(config, api_key=None):
        if config["llm"]["provider"] == "broken":
            raise ValueError("bad provider")
        return _FakeProvider(name="good")

    runtime = ProviderRuntime(config, factory=factory)
    before = runtime._provider
    with pytest.raises(ValueError, match="bad provider"):
        runtime.swap(_config("broken"))
    assert runtime._provider is before
    assert runtime.describe().kind == "ollama"


def test_availability_is_cached_in_description():
    fake = _FakeProvider(available=True)
    runtime = ProviderRuntime(_config(), factory=lambda cfg, api_key=None: fake)
    assert runtime.is_available() is True
    assert runtime.describe().available is True
    fake.available = False
    assert runtime.is_available() is False
    assert runtime.describe().available is False


def test_close_closes_active_provider():
    fake = _FakeProvider()
    runtime = ProviderRuntime(_config(), factory=lambda cfg, api_key=None: fake)
    runtime.close()
    assert fake.closed is True
    runtime.close()  # idempotente
    with pytest.raises(RuntimeError):
        runtime.generate([{"role": "user", "content": "hi"}])


def test_provider_spec_effective_values():
    config = {
        "llm": {
            "provider": "llama_cpp",
            "model": "stale-ollama-name",
            "temperature": None,
            "llama_cpp": {"model_path": "data/models/custom.gguf", "n_ctx": 8192},
        }
    }
    assert effective_model(config) == "custom.gguf"
    assert effective_temperature(config) is None
    assert effective_context_length(config) == 8192
    info = build_provider_info(config)
    assert info.kind == "llama_cpp"
    assert info.model == "custom.gguf"

    config["llm"]["provider"] = "ollama"
    config["llm"]["temperature"] = 0.8
    config["llm"]["ollama"] = {"num_ctx": None}
    assert effective_temperature(config) == 0.8
    assert effective_context_length(config) is None
    config["llm"]["ollama"]["num_ctx"] = 4096
    assert effective_context_length(config) == 4096


def test_sanitize_endpoint_strips_credentials_query_and_fragment():
    assert sanitize_endpoint(
        "https://user:pass@example.com:8443/v1?api_key=secret#top"
    ) == "https://example.com:8443/v1"
    assert sanitize_endpoint("") == ""
    assert sanitize_endpoint(None) == ""
