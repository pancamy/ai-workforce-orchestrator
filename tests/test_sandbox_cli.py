import json

from typer.testing import CliRunner

from workforce import cli
from workforce.execution.sandbox_lab import LabResult, SandboxLabError


def test_sandbox_check_success_does_not_enable_workflow(monkeypatch):
    def fake_run(code, image, *, timeout):
        assert "192.0.2.1" in code and timeout == 20
        return LabResult(json.dumps({"uid": 65534, "root_write": False,
                                    "external_route": False}).encode(), b"", 0,
                         False, False, False, "lab", None)

    monkeypatch.setattr(cli, "run_python", fake_run)
    result = CliRunner().invoke(cli.app, ["sandbox-check", "unused-mock-image"])
    assert result.exit_code == 0
    assert "not security validation" in result.output
    assert "does not" in result.output and "configure the production sandbox image" in result.output


def test_sandbox_check_fails_closed_when_backend_unavailable(monkeypatch):
    def fail(*args, **kwargs):
        raise SandboxLabError("daemon unavailable")

    monkeypatch.setattr(cli, "run_python", fail)
    result = CliRunner().invoke(cli.app, ["sandbox-check", "unused-mock-image"])
    assert result.exit_code == 1
    assert "daemon unavailable" in result.output


def test_sandbox_check_rejects_bad_probe(monkeypatch):
    monkeypatch.setattr(cli, "run_python", lambda *a, **k: LabResult(
        b'{"uid":0,"root_write":true,"external_route":true}', b"", 0, False,
        False, False, "lab", None))
    assert CliRunner().invoke(cli.app, ["sandbox-check", "unused-mock-image"]).exit_code == 1