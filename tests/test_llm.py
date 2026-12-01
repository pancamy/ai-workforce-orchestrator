from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from pydantic import ValidationError

from workforce.core.config import WorkforceConfig, local_ollama_url
from workforce.core.hardware import HardwareInfo, detect_hardware
from workforce.core.llm import OllamaProvider, parse_json_response


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in (
        "WORKFORCE_OLLAMA_BASE_URL", "WORKFORCE_OLLAMA_MODEL",
        "WORKFORCE_OLLAMA_CONTEXT_TOKENS", "WORKFORCE_OLLAMA_OUTPUT_TOKENS",
        "WORKFORCE_OLLAMA_MAX_INPUT_BYTES", "WORKFORCE_OLLAMA_MAX_OUTPUT_BYTES",
    ):
        monkeypatch.delenv(key, raising=False)


@pytest.fixture
def client(monkeypatch):
    instance = Mock()
    instance.chat.return_value = SimpleNamespace(message=SimpleNamespace(content='{"ok":true}'))
    factory = Mock(return_value=instance)
    monkeypatch.setattr("workforce.core.llm.ollama.Client", factory)
    return factory, instance


@pytest.mark.parametrize(("url", "normalized"), [
    ("http://localhost:11434", "http://127.0.0.1:11434"),
    ("http://LOCALHOST/", "http://127.0.0.1"),
    ("http://127.3.2.1:42", "http://127.3.2.1:42"),
    ("https://[::1]:11434", "https://[::1]:11434"),
    ("http://[::ffff:127.0.0.1]", "http://127.0.0.1"),
])
def test_local_origins(url, normalized, client):
    assert local_ollama_url(url) == normalized
    assert WorkforceConfig(ollama_base_url=url).ollama_base_url == url
    OllamaProvider(url, "model")
    client[0].assert_called_once_with(host=normalized, timeout=180.0, trust_env=False,
                                      follow_redirects=False)


@pytest.mark.parametrize("url", [
    "http://example.com", "http://localhost.example.com", "http://127.0.0.1.evil",
    "http://127.0.0.1@evil.example", "http://user:pass@127.0.0.1",
    "http://@localhost", "http://0.0.0.0", "http://192.168.1.1", "http://[::]",
    "http://[::ffff:192.168.1.1]", "http://[::1%25lo0]", "http://[::1]evil", "http://127.1",
    "http://2130706433", "http://localhost:0", "http://localhost:65536",
    "http://localhost:", "http://localhost/path", "http://localhost?x=1",
    "http://localhost#fragment", "http://localhost\\@evil", "http://local\nhost",
    "ftp://localhost", "localhost:11434", "", " http://localhost",
])
def test_invalid_origins_rejected_by_config_and_provider(url, client):
    with pytest.raises(ValueError):
        WorkforceConfig(ollama_base_url=url)
    with pytest.raises(ValueError):
        OllamaProvider(url, "model")
    client[0].assert_not_called()


@pytest.mark.parametrize(("requested", "available", "expected"), [
    ("coder:3b", ["coder:3b"], True),
    ("coder:3b", ["coder:7b"], False),
    ("coder:3b", ["coder:3b-extra"], False),
    ("coder", ["coder:3b"], False),
    ("coder", ["coder:latest"], True),
    ("coder:latest", ["coder"], True),
    ("registry:5000/org/coder", ["registry:5000/org/coder:latest"], True),
    ("coder", [], False),
])
def test_exact_model_availability(requested, available, expected, client):
    client[1].list.return_value = SimpleNamespace(models=[
        SimpleNamespace(model=name, name=None) for name in available
    ])
    provider = OllamaProvider("http://localhost", requested)
    assert provider.available()[0] is expected


def test_availability_transport_failure(client):
    client[1].list.side_effect = OSError("offline")
    ready, detail = OllamaProvider("http://localhost", "model").available()
    assert not ready
    assert "offline" in detail


def test_real_client_disables_proxy_and_redirects(monkeypatch):
    monkeypatch.setenv("HTTP_PROXY", "http://remote.example:8888")
    provider = OllamaProvider("http://localhost:11434", "model")
    transport = provider.client._client
    try:
        assert str(transport.base_url) == "http://127.0.0.1:11434"
        assert transport.follow_redirects is False
        assert transport.trust_env is False
    finally:
        transport.close()


def test_model_list_uses_name_when_model_field_is_empty(client):
    client[1].list.return_value = SimpleNamespace(models=[
        SimpleNamespace(model=None, name="coder:latest"),
        SimpleNamespace(model=None, name=None),
    ])
    assert OllamaProvider("http://localhost", "coder").available()[0]


def test_limits_flow_from_saved_config_and_environment(client, monkeypatch, tmp_path):
    config_path = tmp_path / ".config" / "local-ai-workforce" / "config.toml"
    WorkforceConfig(ollama_context_tokens=4096, ollama_output_tokens=128,
                    ollama_max_input_bytes=50, ollama_max_output_bytes=50).save(config_path)
    monkeypatch.setenv("WORKFORCE_OLLAMA_OUTPUT_TOKENS", "64")
    provider = OllamaProvider("http://localhost", "model")
    assert provider.complete("system", "prompt") == '{"ok":true}'
    options = client[1].chat.call_args.kwargs["options"]
    assert options == {"temperature": 0.1, "num_ctx": 4096, "num_predict": 64}
    assert provider.limits.ollama_max_input_bytes == 50


def test_explicit_limits_reject_large_utf8_input_and_output(client):
    provider = OllamaProvider("http://localhost", "model", context_tokens=256,
                              output_tokens=10, max_input_bytes=5, max_output_bytes=4)
    with pytest.raises(ValueError, match="input"):
        provider.complete("éé", "é")
    client[1].chat.assert_not_called()
    client[1].chat.return_value.message.content = "ééé"
    with pytest.raises(ValueError, match="output"):
        provider.complete("é", "a")


@pytest.mark.parametrize("content", [None, "", " \n\t"])
def test_empty_output_is_failure(content, client):
    client[1].chat.return_value.message.content = content
    with pytest.raises(ValueError, match="empty output"):
        OllamaProvider("http://localhost", "model").complete("system", "prompt")


def test_limit_validation(client):
    with pytest.raises(ValidationError):
        WorkforceConfig(ollama_context_tokens=512, ollama_output_tokens=512)
    with pytest.raises(ValidationError):
        OllamaProvider("http://localhost", "model", context_tokens=512, output_tokens=512,
                       max_input_bytes=100, max_output_bytes=100)
    with pytest.raises(ValidationError):
        WorkforceConfig(ollama_max_input_bytes=0)
    client[0].assert_not_called()


def test_parse_json_validation():
    assert parse_json_response('{"ok": true}') == {"ok": True}
    with pytest.raises(ValueError, match="invalid JSON"):
        parse_json_response("not json")
    with pytest.raises(TypeError, match="JSON object"):
        parse_json_response("[]")


def test_hardware_detection_macos(monkeypatch):
    monkeypatch.setattr("workforce.core.hardware.sys.platform", "darwin")
    run = Mock(return_value=SimpleNamespace(stdout="8589934592\n"))
    monkeypatch.setattr("workforce.core.hardware.subprocess.run", run)
    monkeypatch.setattr("workforce.core.hardware.os.cpu_count", lambda: 8)
    monkeypatch.delattr("workforce.core.hardware.os.sched_getaffinity", raising=False)
    assert detect_hardware() == HardwareInfo(8589934592, 8)
    assert run.call_args.args[0] == ["/usr/sbin/sysctl", "-n", "hw.memsize"]


def test_hardware_detection_linux_and_affinity(monkeypatch):
    monkeypatch.setattr("workforce.core.hardware.sys.platform", "linux")
    monkeypatch.setattr("workforce.core.hardware.os.sysconf",
                        lambda key: {"SC_PHYS_PAGES": 100, "SC_PAGE_SIZE": 4096}[key])
    monkeypatch.setattr("workforce.core.hardware.os.sched_getaffinity", lambda _: {1, 2}, raising=False)
    assert detect_hardware() == HardwareInfo(409600, 2)


def test_hardware_detection_fails_safely(monkeypatch):
    monkeypatch.setattr("workforce.core.hardware.sys.platform", "darwin")
    monkeypatch.setattr("workforce.core.hardware.subprocess.run", Mock(side_effect=OSError("unavailable")))
    monkeypatch.delattr("workforce.core.hardware.os.sched_getaffinity", raising=False)
    monkeypatch.setattr("workforce.core.hardware.os.cpu_count", lambda: None)
    assert detect_hardware() == HardwareInfo(None, None)


def test_hardware_detection_sysconf_and_affinity_failure(monkeypatch):
    monkeypatch.setattr("workforce.core.hardware.sys.platform", "linux")
    monkeypatch.setattr("workforce.core.hardware.os.sysconf", Mock(side_effect=ValueError("unknown")))
    monkeypatch.setattr("workforce.core.hardware.os.sched_getaffinity", Mock(side_effect=OSError()),
                        raising=False)
    monkeypatch.setattr("workforce.core.hardware.os.cpu_count", lambda: 4)
    assert detect_hardware() == HardwareInfo(None, 4)