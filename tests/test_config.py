import pytest

from workforce.core.config import WorkforceConfig


def test_defaults_are_deny_by_default(tmp_path):
    cfg = WorkforceConfig.load(tmp_path / "absent.toml")
    assert cfg.allow_write is False
    assert cfg.allow_git is False
    assert cfg.allow_tests is False
    assert cfg.max_concurrency == 1
    assert cfg.max_agent_steps == 0
    assert cfg.allow_read is True
    assert cfg.project_learning_enabled is False
    assert cfg.max_consultations_per_task == 3


def test_config_round_trip(tmp_path):
    path = tmp_path / "config.toml"
    cfg = WorkforceConfig(ollama_model="local-coder", project_path=tmp_path,
                          database_url="postgresql://user:secret@localhost/db",
                          allow_git=True, max_agent_steps=4)
    cfg.save(path)
    loaded = WorkforceConfig.load(path)
    assert loaded.ollama_model == "local-coder"
    assert loaded.project_path == tmp_path
    assert loaded.allow_git is True
    assert loaded.max_agent_steps == 4
    assert loaded.project_learning_enabled is False
    assert "secret" not in path.read_text(encoding="utf-8")


def test_database_url_loads_from_environment_and_dotenv(tmp_path, monkeypatch):
    database_url = "postgresql://workforce:secret@127.0.0.1:54329/workforce"
    config_path = tmp_path / "config.toml"
    WorkforceConfig().save(config_path)
    dotenv_path = tmp_path / ".env"
    dotenv_path.write_text(f"WORKFORCE_DATABASE_URL={database_url}\n", encoding="utf-8")
    monkeypatch.delenv("WORKFORCE_DATABASE_URL", raising=False)

    assert WorkforceConfig.load(config_path, dotenv_path=dotenv_path).database_url == database_url
    monkeypatch.setenv("WORKFORCE_DATABASE_URL", "postgresql://shell:secret@127.0.0.1:54329/workforce")
    assert "shell" in WorkforceConfig.load(config_path, dotenv_path=dotenv_path).database_url


def test_consultation_cap_is_configurable_and_bounded(tmp_path, monkeypatch):
    config_path = tmp_path / "config.toml"
    WorkforceConfig(max_consultations_per_task=5).save(config_path)
    assert WorkforceConfig.load(config_path).max_consultations_per_task == 5
    monkeypatch.setenv("WORKFORCE_MAX_CONSULTATIONS_PER_TASK", "2")
    assert WorkforceConfig.load(config_path).max_consultations_per_task == 2
    monkeypatch.setenv("WORKFORCE_MAX_CONSULTATIONS_PER_TASK", "11")
    with pytest.raises(ValueError):
        WorkforceConfig.load(config_path)


def test_project_learning_can_be_disabled_by_config_or_environment(tmp_path, monkeypatch):
    path = tmp_path / "config.toml"
    WorkforceConfig(project_learning_enabled=False).save(path)
    assert WorkforceConfig.load(path).project_learning_enabled is False
    monkeypatch.setenv("WORKFORCE_PROJECT_LEARNING_ENABLED", "true")
    assert WorkforceConfig.load(path).project_learning_enabled is True


@pytest.mark.parametrize(("value", "expected"), [("enabled", True), ("disabled", False)])
def test_auto_train_accepts_enabled_disabled_values(tmp_path, monkeypatch, value, expected):
    monkeypatch.setenv("WORKFORCE_AUTO_TRAIN", value)
    assert WorkforceConfig.load(tmp_path / "absent.toml").project_learning_enabled is expected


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
