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


def test_implicit_load_reads_dotenv_and_real_environment_wins(tmp_path, monkeypatch):
    home = tmp_path / "home"
    config_dir = home / ".config" / "local-ai-workforce"
    config_dir.mkdir(parents=True)
    (config_dir / "config.toml").write_text(
        'project_path = "/from/config"\nollama_model = "config-model"\n', encoding="utf-8")
    (tmp_path / ".env").write_text(
        'WORKFORCE_PROJECT_PATH="/from/dotenv"\n'
        'WORKFORCE_OLLAMA_MODEL=dotenv-model\n'
        'UNRELATED_SECRET=not-loaded\n',
        encoding="utf-8",
    )
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("pathlib.Path.home", lambda: home)
    monkeypatch.setenv("WORKFORCE_PROJECT_PATH", "/from/shell")

    config = WorkforceConfig.load()
    assert str(config.project_path) == "/from/shell"
    assert config.ollama_model == "dotenv-model"
    assert not hasattr(config, "unrelated_secret")

    monkeypatch.delenv("WORKFORCE_PROJECT_PATH")
    assert str(WorkforceConfig.load().project_path) == "/from/dotenv"


def test_explicit_config_path_does_not_implicitly_read_cwd_dotenv(tmp_path, monkeypatch):
    config_path = tmp_path / "config.toml"
    config_path.write_text('project_path = "/from/config"\n', encoding="utf-8")
    (tmp_path / ".env").write_text('WORKFORCE_PROJECT_PATH=/from/dotenv\n', encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("WORKFORCE_PROJECT_PATH", raising=False)

    assert str(WorkforceConfig.load(config_path).project_path) == "/from/config"
