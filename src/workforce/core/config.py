from __future__ import annotations

import os
import re
import tomllib
from ipaddress import ip_address
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from workforce.core.hardware import detect_hardware, recommend_resources

_SANDBOX_IMAGE = re.compile(
    r"(?:sha256:[0-9a-f]{64}|"
    r"(?:[a-z0-9]+(?:[._-][a-z0-9]+)*(?::[0-9]{1,5})?/)*"
    r"[a-z0-9]+(?:[._-][a-z0-9]+)*@sha256:[0-9a-f]{64})\Z",
    re.ASCII,
)


def default_context_tokens() -> int:
    return recommend_resources(detect_hardware()).context_tokens


def local_ollama_url(value: str) -> str:
    """Validate an Ollama origin and pin localhost to a numeric loopback address."""
    if not value or any(ord(char) <= 32 or ord(char) == 127 for char in value):
        raise ValueError("Ollama URL must be a local HTTP(S) origin without whitespace")
    if any(char in value for char in "\\?#"):
        raise ValueError("Ollama URL must not contain a query, fragment, or backslash")
    try:
        parsed = urlsplit(value)
        host, port = parsed.hostname, parsed.port
    except ValueError as exc:
        raise ValueError("Invalid Ollama URL") from exc
    if parsed.netloc.startswith("["):
        suffix = parsed.netloc.partition("]")[2]
        if suffix and (not suffix.startswith(":") or not suffix[1:].isascii()
                       or not suffix[1:].isdigit()):
            raise ValueError("Invalid Ollama URL authority")
    if (parsed.scheme not in {"http", "https"} or not host or not parsed.netloc
            or parsed.username is not None or parsed.password is not None
            or "@" in parsed.netloc or parsed.netloc.endswith(":")
            or parsed.path not in {"", "/"} or (port is not None and port == 0)):
        raise ValueError("Ollama URL must be a local HTTP(S) origin without credentials")
    if host == "localhost":
        host = "127.0.0.1"
    else:
        try:
            address = ip_address(host)
        except ValueError as exc:
            raise ValueError("Ollama host must be localhost or a numeric loopback address") from exc
        if address.version == 6 and address.ipv4_mapped is not None:
            address = address.ipv4_mapped
        if not address.is_loopback or "%" in host:
            raise ValueError("Ollama host must be localhost or a numeric loopback address")
        host = f"[{address}]" if address.version == 6 else str(address)
    return f"{parsed.scheme}://{host}" + (f":{port}" if port is not None else "")


class ModelLimits(BaseModel):
    ollama_context_tokens: int = Field(default_factory=default_context_tokens, ge=256, le=131072)
    ollama_output_tokens: int = Field(default=1024, ge=1, le=32768)
    ollama_max_input_bytes: int = Field(default=24000, ge=1, le=1_000_000)
    ollama_max_output_bytes: int = Field(default=65536, ge=1, le=1_000_000)
    # None preserves Ollama's existing thread selection; callers can opt into a recommendation.
    ollama_num_threads: int | None = Field(default=None, ge=1, le=256)

    @model_validator(mode="after")
    def validate_token_budget(self) -> ModelLimits:
        if self.ollama_output_tokens >= self.ollama_context_tokens:
            raise ValueError("Ollama output token budget must be smaller than its context")
        return self


class WorkforceConfig(ModelLimits):
    model_config = ConfigDict(extra="forbid")
    ollama_base_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "qwen2.5-coder:3b"
    database_url: str = "postgresql://workforce:workforce-local@127.0.0.1:54329/workforce"
    project_path: Path | None = None
    sandbox_image: str | None = None
    state_dir: Path = Path.home() / ".local" / "state" / "local-ai-workforce"
    max_concurrency: int = Field(default=1, ge=1, le=4)
    # Zero means no per-agent step cap; workflow model budgets remain in force.
    max_agent_steps: int = Field(default=0, ge=0, le=10000)
    max_revisions: int = Field(default=2, ge=0, le=5)
    max_consultations_per_task: int = Field(default=3, ge=0, le=10)
    workflow_max_model_calls: int = Field(default=32, ge=1, le=10000)
    workflow_max_requested_tokens: int = Field(default=262144, ge=1, le=1_000_000_000)
    command_timeout_seconds: int = Field(default=120, ge=1, le=900)
    max_file_bytes: int = Field(default=1_000_000, ge=1024, le=10_000_000)
    allow_read: bool = True
    allow_write: bool = False
    allow_git: bool = False
    allow_tests: bool = False
    project_learning_enabled: bool = False

    @field_validator("ollama_base_url")
    @classmethod
    def validate_ollama_url(cls, value: str) -> str:
        local_ollama_url(value)
        return value

    @field_validator("sandbox_image")
    @classmethod
    def validate_sandbox_image(cls, value: str | None) -> str | None:
        if value is not None and (len(value) > 255 or not _SANDBOX_IMAGE.fullmatch(value)):
            raise ValueError("sandbox_image must be a local sha256 image ID or repository@sha256 digest")
        return value

    @classmethod
    def load(cls, path: Path | None = None, *, dotenv_path: Path | None = None) -> WorkforceConfig:
        config_path = path or Path.home() / ".config" / "local-ai-workforce" / "config.toml"
        values: dict = {}
        if config_path.exists():
            with config_path.open("rb") as stream:
                values = tomllib.load(stream)
        env_map = {
            "WORKFORCE_OLLAMA_BASE_URL": "ollama_base_url",
            "WORKFORCE_OLLAMA_MODEL": "ollama_model",
            "WORKFORCE_DATABASE_URL": "database_url",
            "WORKFORCE_PROJECT_PATH": "project_path",
            "WORKFORCE_SANDBOX_IMAGE": "sandbox_image",
            "WORKFORCE_PROJECT_LEARNING_ENABLED": "project_learning_enabled",
            "WORKFORCE_AUTO_TRAIN": "project_learning_enabled",
            "WORKFORCE_MAX_CONCURRENCY": "max_concurrency",
            "WORKFORCE_MAX_AGENT_STEPS": "max_agent_steps",
            "WORKFORCE_MAX_REVISIONS": "max_revisions",
            "WORKFORCE_MAX_CONSULTATIONS_PER_TASK": "max_consultations_per_task",
            "WORKFORCE_OLLAMA_CONTEXT_TOKENS": "ollama_context_tokens",
            "WORKFORCE_OLLAMA_OUTPUT_TOKENS": "ollama_output_tokens",
            "WORKFORCE_OLLAMA_MAX_INPUT_BYTES": "ollama_max_input_bytes",
            "WORKFORCE_OLLAMA_MAX_OUTPUT_BYTES": "ollama_max_output_bytes",
            "WORKFORCE_OLLAMA_NUM_THREADS": "ollama_num_threads",
            "WORKFORCE_MAX_MODEL_CALLS": "workflow_max_model_calls",
            "WORKFORCE_MAX_REQUESTED_TOKENS": "workflow_max_requested_tokens",
        }
        # An implicit application load may use a project-local .env. Explicit
        # TOML paths remain deterministic for callers/tests unless dotenv_path
        # is deliberately supplied. Actual process environment always wins.
        if dotenv_path is None and path is None:
            dotenv_path = Path.cwd() / ".env"
        if dotenv_path is not None and dotenv_path.is_file():
            dotenv = dotenv_values(dotenv_path, interpolate=False)
            values.update({env_map[key]: value for key, value in dotenv.items()
                           if key in env_map and value is not None})
        for env, key in env_map.items():
            if env in os.environ:
                values[key] = os.environ[env]
        learning_value = values.get("project_learning_enabled")
        if isinstance(learning_value, str):
            normalized = learning_value.strip().casefold()
            if normalized in {"enabled", "yes", "true", "1"}:
                values["project_learning_enabled"] = True
            elif normalized in {"disabled", "no", "false", "0"}:
                values["project_learning_enabled"] = False
        for key in ("max_concurrency", "max_agent_steps", "max_revisions",
                "max_consultations_per_task"):
            if key in values:
                values[key] = int(values[key])
        if values.get("project_path"):
            values["project_path"] = Path(values["project_path"]).expanduser()
        return cls.model_validate(values)

    def save(self, path: Path | None = None) -> Path:
        config_path = path or Path.home() / ".config" / "local-ai-workforce" / "config.toml"
        config_path.parent.mkdir(parents=True, exist_ok=True)
        values = self.model_dump(mode="json")
        # Connection URLs may contain credentials; keep them in environment files,
        # not in the broadly shared user configuration file.
        values.pop("database_url", None)
        lines = []
        for key, value in values.items():
            if value is None:
                continue
            if isinstance(value, bool):
                rendered = str(value).lower()
            elif isinstance(value, int):
                rendered = str(value)
            else:
                rendered = '"' + str(value).replace('\\', '\\\\').replace('"', '\\"') + '"'
            lines.append(f"{key} = {rendered}")
        config_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return config_path
