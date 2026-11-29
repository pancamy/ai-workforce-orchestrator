from __future__ import annotations

import json
from typing import Protocol

import ollama

from workforce.config import ModelLimits, WorkforceConfig, local_ollama_url


class ModelProvider(Protocol):
    def available(self) -> tuple[bool, str]: ...
    def complete(self, system: str, prompt: str) -> str: ...


class OllamaProvider:
    def __init__(self, base_url: str, model: str, timeout: float = 180.0, *,
                 context_tokens: int | None = None, output_tokens: int | None = None,
                 max_input_bytes: int | None = None, max_output_bytes: int | None = None):
        # Validate even when this provider is constructed without WorkforceConfig.
        host = local_ollama_url(base_url)
        overrides = {
            "ollama_context_tokens": context_tokens,
            "ollama_output_tokens": output_tokens,
            "ollama_max_input_bytes": max_input_bytes,
            "ollama_max_output_bytes": max_output_bytes,
        }
        values = {key: value for key, value in overrides.items() if value is not None}
        if len(values) != len(overrides):
            configured = WorkforceConfig.load()
            values = {**{key: getattr(configured, key) for key in overrides}, **values}
        self.limits = ModelLimits.model_validate(values)
        self.client = ollama.Client(host=host, timeout=timeout, trust_env=False,
                                    follow_redirects=False)
        self.model = model

    def available(self) -> tuple[bool, str]:
        try:
            models = self.client.list().models
            names = {name for model in models for name in (model.model or model.name,) if name}

            def canonical(name: str) -> str:
                return name if ":" in name.rsplit("/", 1)[-1] else name + ":latest"

            if canonical(self.model) not in {canonical(name) for name in names}:
                return False, f"Model {self.model!r} is not pulled. Available: {', '.join(sorted(names)) or '(none)'}"
            return True, f"Ollama reachable; {self.model} is available"
        except Exception as exc:  # noqa: BLE001 - any transport/runtime failure means unavailable
            return False, f"Ollama unavailable at configured endpoint: {exc}"

    def complete(self, system: str, prompt: str) -> str:
        input_size = len(system.encode("utf-8")) + len(prompt.encode("utf-8"))
        if input_size > self.limits.ollama_max_input_bytes:
            raise ValueError("Ollama input exceeds configured byte limit")
        response = self.client.chat(model=self.model, messages=[
            {"role": "system", "content": system}, {"role": "user", "content": prompt}
        ], format="json", options={"temperature": 0.1,
                                   "num_ctx": self.limits.ollama_context_tokens,
                                   "num_predict": self.limits.ollama_output_tokens})
        content = response.message.content
        if not content or not content.strip():
            raise ValueError("Local model returned empty output")
        if len(content.encode("utf-8")) > self.limits.ollama_max_output_bytes:
            raise ValueError("Ollama output exceeds configured byte limit")
        return content


def parse_json_response(text: str) -> dict:
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Local model returned invalid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise TypeError("Local model response must be a JSON object")
    return value
