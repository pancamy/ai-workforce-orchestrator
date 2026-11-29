from workforce.config import WorkforceConfig


def test_defaults_are_deny_by_default(tmp_path):
    cfg = WorkforceConfig.load(tmp_path / "absent.toml")
    assert cfg.allow_write is False
    assert cfg.allow_git is False
    assert cfg.allow_tests is False
    assert cfg.max_concurrency == 1
    assert cfg.max_agent_steps == 0
    assert cfg.allow_read is True


def test_config_round_trip(tmp_path):
    path = tmp_path / "config.toml"
    cfg = WorkforceConfig(ollama_model="local-coder", project_path=tmp_path,
                          allow_git=True, max_agent_steps=4)
    cfg.save(path)
    loaded = WorkforceConfig.load(path)
    assert loaded.ollama_model == "local-coder"
    assert loaded.project_path == tmp_path
    assert loaded.allow_git is True
    assert loaded.max_agent_steps == 4


def test_unlimited_step_default_persists_and_environment_can_override(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    WorkforceConfig().save(path)
    assert WorkforceConfig.load(path).max_agent_steps == 0
    monkeypatch.setenv("WORKFORCE_MAX_AGENT_STEPS", "35")
    assert WorkforceConfig.load(path).max_agent_steps == 35
    monkeypatch.setenv("WORKFORCE_MAX_AGENT_STEPS", "0")
    assert WorkforceConfig.load(path).max_agent_steps == 0
