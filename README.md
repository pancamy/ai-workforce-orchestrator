# Local AI Workforce

A local-first software engineering workforce prototype for authorized repositories. The CLI uses Ollama for real inference, LangGraph for orchestration, SQLite for persistent work state, and isolated Git worktrees for agent edits. This repository implements the Workforce platform only; StockMindAI was not inspected or changed. **Phase 1 is not complete or safe for unattended use on real projects.** See the [Phase 1 core report](docs/reports/PHASE_1_CORE_REPORT.md).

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
6. Configure `allow_git=true`, `allow_write=true`, and `allow_tests=true` only after reviewing the [security guide](docs/reference/SECURITY.md). Defaults are deny.

## CLI

- `workforce start` checks Ollama/model availability and initializes local state.
- `workforce status`, `health`, `employees`, `tasks`, `report` show readiness and persisted state.
- `workforce run "..."` asks the Director to plan, delegates tasks, runs isolated worktrees, review, and QA.
- `workforce approve TASK_ID` / `reject TASK_ID` records a human decision.
- `workforce config` shows configuration; `workforce config set FIELD VALUE` changes a setting.
- `workforce stop` reports that synchronous CLI execution has no background daemon to stop.

See the [documentation index](docs/README.md) for [installation](docs/guides/INSTALLATION.md), [operations](docs/guides/OPERATIONS.md), [architecture](docs/reference/ARCHITECTURE.md), [security](docs/reference/SECURITY.md), and project reports.

## Verification

Run `pytest`. Tests use fake model providers only in tests; the production path uses the configured local Ollama server. A synthetic live inference succeeded, but a live autonomous end-to-end run has not been verified. See the [Phase 1 report](docs/reports/PHASE_1_CORE_REPORT.md) for test results and outstanding risks.
