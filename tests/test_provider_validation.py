from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from src.llm import provider_validation as pv
from src.llm.provider_specs import ProviderInfo


def _models(*names):
    return SimpleNamespace(models=[SimpleNamespace(model=n) for n in names])


class TestOllamaDiscovery:
    def test_lists_models_and_validates_model(self, mocker):
        client = mocker.patch("ollama.Client")
        client.return_value.list.return_value = _models(
            "llama3.2:1b", "qwen2.5:7b"
        )
        result = pv.validate_provider(
            "ollama",
            endpoint="http://localhost:11434",
            model="llama3.2:1b",
        )
        assert result.ok is True
        assert result.code == "ok"
        assert result.models == ["llama3.2:1b", "qwen2.5:7b"]

    def test_model_matches_without_tag(self, mocker):
        client = mocker.patch("ollama.Client")
        client.return_value.list.return_value = _models("llama3.2:latest")
        result = pv.validate_provider(
            "ollama",
            endpoint="http://localhost:11434",
            model="llama3.2:1b",
        )
        assert result.ok is True

    def test_reports_model_not_found(self, mocker):
        client = mocker.patch("ollama.Client")
        client.return_value.list.return_value = _models("other:latest")
        result = pv.validate_provider(
            "ollama",
            endpoint="http://localhost:11434",
            model="missing",
        )
        assert result.ok is False
        assert result.code == "model_not_found"
        assert result.models == ["other:latest"]

    def test_reports_unreachable(self, mocker):
        client = mocker.patch("ollama.Client")
        client.return_value.list.side_effect = ConnectionError("refused")
        result = pv.validate_provider(
            "ollama",
            endpoint="http://localhost:11434",
            model="llama3.2:1b",
        )
        assert result.ok is False
        assert result.code == "unreachable"

    def test_invalid_endpoint_does_not_call_network(self, mocker):
        client = mocker.patch("ollama.Client")
        result = pv.validate_provider(
            "ollama", endpoint="not-a-url", model="x"
        )
        assert result.ok is False
        assert result.code == "invalid_endpoint"
        client.assert_not_called()


class TestOpenAIDiscovery:
    def test_lists_and_validates_model(self, mocker):
        openai_cls = mocker.patch("openai.OpenAI")
        openai_cls.return_value.models.list.return_value = SimpleNamespace(
            data=[SimpleNamespace(id="gpt-a"), SimpleNamespace(id="gpt-b")]
        )
        result = pv.validate_provider(
            "openai_compatible",
            endpoint="https://api.example.com",
            model="gpt-b",
            api_key="sk-test",
        )
        assert result.ok is True
        assert result.models == ["gpt-a", "gpt-b"]
        kwargs = openai_cls.call_args.kwargs
        assert kwargs["base_url"] == "https://api.example.com/v1"
        assert kwargs["api_key"] == "sk-test"
        assert kwargs["max_retries"] == 0

    def test_auth_failure_code(self, mocker):
        exc = Exception("unauthorized sk-secret")
        exc.status_code = 401
        openai_cls = mocker.patch("openai.OpenAI")
        openai_cls.return_value.models.list.side_effect = exc
        result = pv.validate_provider(
            "openai_compatible",
            endpoint="https://api.example.com",
            model="gpt",
            api_key="sk-secret",
        )
        assert result.ok is False
        assert result.code == "auth_failed"
        assert "sk-secret" not in result.detail

    @pytest.mark.parametrize(
        "status, code",
        [(429, "rate_limited"), (404, "not_found"), (500, "http_error")],
    )
    def test_http_error_mapping(self, mocker, status, code):
        exc = Exception("failure")
        exc.status_code = status
        openai_cls = mocker.patch("openai.OpenAI")
        openai_cls.return_value.models.list.side_effect = exc
        result = pv.discover_models(
            "openai_compatible",
            endpoint="https://api.example.com",
            api_key="k",
        )
        assert result.ok is False
        assert result.code == code

    def test_405_is_inconclusive_discovery_unsupported(self, mocker):
        exc = Exception("method not allowed")
        exc.status_code = 405
        openai_cls = mocker.patch("openai.OpenAI")
        openai_cls.return_value.models.list.side_effect = exc
        result = pv.validate_provider(
            "openai_compatible",
            endpoint="https://api.example.com",
            model="manual-model",
        )
        assert result.ok is None
        assert result.code == "discovery_unsupported"

    def test_timeout_mapping(self, mocker):
        class APITimeoutError(Exception):
            pass

        openai_cls = mocker.patch("openai.OpenAI")
        openai_cls.return_value.models.list.side_effect = APITimeoutError("slow")
        result = pv.discover_models(
            "openai_compatible", endpoint="https://api.example.com"
        )
        assert result.ok is False
        assert result.code == "timeout"


class TestLlamaValidation:
    def test_valid_gguf(self, mocker, tmp_path):
        model = tmp_path / "model.gguf"
        model.write_bytes(b"GGUFdata")
        mocker.patch.object(pv, "is_llama_cpp_available", return_value=True)
        result = pv.validate_provider(
            "llama_cpp", model_path=str(model)
        )
        assert result.ok is True
        assert result.code == "ok"

    def test_missing_file(self, mocker, tmp_path):
        mocker.patch.object(pv, "is_llama_cpp_available", return_value=True)
        result = pv.validate_provider(
            "llama_cpp", model_path=str(tmp_path / "missing.gguf")
        )
        assert result.ok is False
        assert result.code == "model_missing"

    def test_invalid_header(self, mocker, tmp_path):
        bad = tmp_path / "bad.gguf"
        bad.write_bytes(b"nope")
        mocker.patch.object(pv, "is_llama_cpp_available", return_value=True)
        result = pv.validate_provider("llama_cpp", model_path=str(bad))
        assert result.ok is False
        assert result.code == "invalid_gguf"

    def test_runtime_missing(self, mocker, tmp_path):
        mocker.patch.object(pv, "is_llama_cpp_available", return_value=False)
        result = pv.validate_provider(
            "llama_cpp", model_path=str(tmp_path / "model.gguf")
        )
        assert result.ok is False
        assert result.code == "llama_unavailable"

    def test_discover_local_models(self, mocker, tmp_path):
        (tmp_path / "a.gguf").write_bytes(b"GGUF")
        (tmp_path / "b.gguf").write_bytes(b"GGUF")
        (tmp_path / "notes.txt").write_text("x")
        mocker.patch.object(pv.download_mod, "model_dir", return_value=tmp_path)
        mocker.patch.object(
            pv.download_mod,
            "default_model_path",
            return_value=tmp_path / "b.gguf",
        )
        models = pv.discover_local_models()
        assert len(models) == 2
        assert all(path.endswith(".gguf") for path in models)


def test_provider_info_display_name():
    info = ProviderInfo(kind="ollama", model="llama3.2:1b")
    assert info.display_name == "Ollama · llama3.2:1b"
    assert ProviderInfo(kind="custom", model="x").label == "custom"
