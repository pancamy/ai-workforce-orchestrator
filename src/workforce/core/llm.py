from __future__ import annotations

import json
from dataclasses import dataclass
from threading import Lock
from typing import Protocol

import ollama

from workforce.core.config import ModelLimits, WorkforceConfig, local_ollama_url


class ModelProvider(Protocol):
    def available(self) -> tuple[bool, str]: ...
    def complete(self, system: str, prompt: str) -> str: ...


class BudgetExceededError(RuntimeError):
    """A model request was refused before reaching the inference API."""


@dataclass(frozen=True)
class BudgetSnapshot:
    calls: int
    requested_tokens: int
    max_calls: int
    max_requested_tokens: int


class WorkflowBudget:
    """Thread-safe, per-run reservation of API calls and requested capacity.

    Each attempted chat reserves num_ctx + num_predict. This intentionally
    double-counts the output allowance if it fits within the context window;
    it is a request budget, not a measurement or upper bound of actual tokens.
    Reservations are never refunded, including on transport or response errors.
    """

    def __init__(self, max_calls: int, max_requested_tokens: int):
        if (type(max_calls) is not int or max_calls < 1
                or type(max_requested_tokens) is not int or max_requested_tokens < 1):
            raise ValueError("Workflow budget limits must be positive integers")
        self._max_calls = max_calls
        self._max_requested_tokens = max_requested_tokens
        self._calls = 0
        self._requested_tokens = 0
        self._lock = Lock()

    @classmethod
    def from_config(cls, config: WorkforceConfig) -> WorkflowBudget:
        return cls(config.workflow_max_model_calls, config.workflow_max_requested_tokens)

    def snapshot(self) -> BudgetSnapshot:
        with self._lock:
            return BudgetSnapshot(self._calls, self._requested_tokens,
                                  self._max_calls, self._max_requested_tokens)

    def _reserve(self, requested_tokens: int) -> None:
        if type(requested_tokens) is not int or requested_tokens < 1:
            raise ValueError("Requested token capacity must be a positive integer")
        with self._lock:
            if self._calls >= self._max_calls:
                raise BudgetExceededError("Workflow model call budget exhausted")
            if self._requested_tokens + requested_tokens > self._max_requested_tokens:
                raise BudgetExceededError("Workflow requested token budget exhausted")
            self._calls += 1
            self._requested_tokens += requested_tokens


class OllamaProvider:
    def __init__(self, base_url: str, model: str, timeout: float = 180.0, *,
                 context_tokens: int | None = None, output_tokens: int | None = None,
                 max_input_bytes: int | None = None, max_output_bytes: int | None = None,
                 num_threads: int | None = None):
        # Validate even when this provider is constructed without WorkforceConfig.
        host = local_ollama_url(base_url)
        overrides = {
            "ollama_context_tokens": context_tokens,
            "ollama_output_tokens": output_tokens,
            "ollama_max_input_bytes": max_input_bytes,
            "ollama_max_output_bytes": max_output_bytes,
            "ollama_num_threads": num_threads,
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
        return self._complete(system, prompt, None)

    def for_run(self, config: WorkforceConfig) -> BudgetedModelProvider:
        """Create a fresh wrapper; share it across every model user in one run."""
        return BudgetedModelProvider(self, WorkflowBudget.from_config(config))

    def _complete(self, system: str, prompt: str, budget: WorkflowBudget | None) -> str:
        # Snapshot and revalidate mutable limits so the reservation matches the actual options.
        limits = ModelLimits.model_validate(self.limits.model_dump())
        input_size = len(system.encode("utf-8")) + len(prompt.encode("utf-8"))
        if input_size > limits.ollama_max_input_bytes:
            raise ValueError("Ollama input exceeds configured byte limit")
        options = {"temperature": 0.1, "num_ctx": limits.ollama_context_tokens,
                   "num_predict": limits.ollama_output_tokens}
        if limits.ollama_num_threads is not None:
            options["num_thread"] = limits.ollama_num_threads
        if budget is not None:
            budget._reserve(limits.ollama_context_tokens + limits.ollama_output_tokens)
        response = self.client.chat(model=self.model, messages=[
            {"role": "system", "content": system}, {"role": "user", "content": prompt}
        ], format="json", options=options)
        content = response.message.content
        if not content or not content.strip():
            raise ValueError("Local model returned empty output")
        if len(content.encode("utf-8")) > limits.ollama_max_output_bytes:
            raise ValueError("Ollama output exceeds configured byte limit")
        return content


class BudgetedModelProvider:
    """ModelProvider adapter enforcing one shared budget at the Ollama chat boundary."""

    def __init__(self, provider: OllamaProvider, budget: WorkflowBudget):
        if not isinstance(provider, OllamaProvider) or not isinstance(budget, WorkflowBudget):
            raise TypeError("A budgeted provider requires an OllamaProvider and WorkflowBudget")
        self._provider = provider
        self.budget = budget

    @property
    def limits(self) -> ModelLimits:
        """Expose a validated snapshot for callers constructing bounded prompts."""
        return ModelLimits.model_validate(self._provider.limits.model_dump())

    def available(self) -> tuple[bool, str]:
        return self._provider.available()

    def complete(self, system: str, prompt: str) -> str:
        return self._provider._complete(system, prompt, self.budget)


def parse_json_response(text: str) -> dict:
    def reject_constant(value: str) -> None:
        raise ValueError(f"Non-standard numeric constant: {value}")

    try:
        value = json.loads(text, parse_constant=reject_constant)
    except ValueError as exc:
        raise ValueError(f"Local model returned invalid JSON: {exc}") from exc
    if not isinstance(value, dict):
        raise TypeError("Local model response must be a JSON object")
    return value
