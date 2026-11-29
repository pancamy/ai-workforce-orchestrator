# Local AI Workforce

A local-first software engineering workforce prototype. The CLI uses Ollama, LangGraph and SQLite. **Repository execution is disabled until a validated sandbox is implemented; Git worktrees alone are not a sandbox.** This repository implements the Workforce platform only; StockMindAI was not inspected or changed. Phase 1 is not complete or safe for unattended use on real projects. See the [Phase 1 core report](docs/reports/PHASE_1_CORE_REPORT.md).

## Requirements

- macOS on Apple Silicon or Intel; Python 3.11+ (environment observed here: Apple Silicon, macOS 26.5.1, 8 GiB unified memory; Python 3.12 is available).
- Git and Ollama installed separately.
- A local Ollama model. On this 8 GiB machine, start with a small quantized coding model such as `qwen2.5-coder:3b`; larger models may exhaust memory. The default model name is configurable.

## Install

1. Install Ollama from its official macOS distribution and start its local service.
2. Pull a model you have enough memory to run, e.g. `ollama pull qwen2.5-coder:3b`.
3. From this directory, create a Python 3.11+ virtual environment, activate it, and install with `python -m pip install -e '.[dev]'`.
4. Check `workforce start` and `workforce employees`.
5. Set the project connector only to a disposable Git repository created for testing. Do not connect a real project until the security limitations are addressed.
6. Review the [security guide](docs/reference/SECURITY.md). Enabling Git or tests in configuration does not bypass the execution safety gate.

## CLI

- `workforce start` checks Ollama/model availability and initializes local state.
- `workforce status`, `health`, `employees`, `tasks`, `report` show readiness and persisted state.
- `workforce run "..."` currently fails closed before planning because a validated isolation backend is unavailable.
- `workforce approve TASK_ID` / `reject TASK_ID` records a human decision.
- `workforce config` shows configuration; `workforce config set FIELD VALUE` changes a setting.
- `workforce stop` requests cooperative cancellation; an in-progress blocking call is not interrupted. `workforce recover RUN_ID` manually abandons a run after the operator verifies its process and children have stopped; it does not resume a workflow.

See the [documentation index](docs/README.md) for installation, CLI, model configuration, employee roster, architecture, security and the [Phase 2 acceptance report](docs/reports/FINAL_ACCEPTANCE_REPORT.md). The acceptance decision is **NOT READY**.

## Verification

Run `pytest`. Some tests deliberately mock the safety gate for trusted disposable repositories; these tests do not demonstrate sandbox isolation. The production path uses the configured local Ollama server. Live autonomous end-to-end execution has not been verified. See the [Phase 1 report](docs/reports/PHASE_1_CORE_REPORT.md).
