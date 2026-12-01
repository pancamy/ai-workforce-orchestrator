# Local AI Workforce

A local-first software engineering workforce preview. The CLI uses Ollama, LangGraph, PostgreSQL in Docker and a digest-pinned Docker sandbox for repository operations. A disposable live end-to-end task has passed. **This is not independently security-certified and is not approved for StockMindAI or sensitive/production repositories.** StockMindAI was not accessed or changed. See the [Phase 2 acceptance report](docs/reports/final-acceptance-report.md).

## Requirements

- macOS on Apple Silicon or Intel; Python 3.11+ (environment observed here: Apple Silicon, macOS 26.5.1, 8 GiB unified memory; Python 3.12 is available).
- Git and Ollama installed separately.
- Docker Desktop and the digest-pinned Workforce sandbox image are optional for `--sandbox`; build them as described in [the sandbox guide](docs/guides/sandbox-eksperimental.md) if you opt in.
- A local Ollama model. On this 8 GiB machine, start with a small quantized coding model such as `qwen2.5-coder:3b`; larger models may exhaust memory. The default model name is configurable.

## Install

Panduan langkah demi langkah dalam Bahasa Indonesia: [Panduan penggunaan](docs/guides/panduan-penggunaan.md).

1. Copy `.env.example` to `.env`; keep the database URL and password local and change the default development credential if needed.
2. Start the database with `docker compose up -d postgres`. PostgreSQL listens on `127.0.0.1:54329` and persists in a named Docker volume.
3. Install Ollama from its official macOS distribution and start its local service; pull a suitable model, e.g. `ollama pull qwen2.5-coder:3b`.
4. From this directory, create a Python 3.11+ virtual environment, activate it, and install with `python -m pip install -e '.[dev]'`.
5. To use the optional sandbox mode, build its image using [the sandbox guide](docs/guides/sandbox-eksperimental.md), then configure `sandbox_image` with the immutable local image ID.
6. Check `workforce health`, `workforce start`, and `workforce employees`. Existing SQLite state under `state_dir/workforce.sqlite3` is imported to PostgreSQL on first connection and retained as a backup.
7. Configure a project path only to a disposable Git repository. The active-checkout default runs with host privileges; keep mutation permissions off unless needed.
8. Review [security boundaries](docs/reference/security.md). Do not connect StockMindAI, production, or sensitive code before independent security review.

## CLI

- `workforce start` checks Ollama/model availability and initializes local state.
- `workforce status`, `health`, `employees`, `tasks`, `report` show readiness and persisted state.
- `workforce run "..."` works in the configured active checkout/branch by default; it creates no new branch or worktree. Mutating tasks require `allow_write`, `allow_git`, and `allow_tests`. Host code/tests run with your account privileges; use only a trusted disposable repository.
- `workforce run "..." --sandbox` explicitly opts into the configured Docker snapshot workflow. The sandbox is defense in depth, not an independently audited security boundary.
- `workforce run --direct-worktree "..."` explicitly uses a linked `workforce/<UUID>` worktree in the configured repository and runs Git, pytest, and argv-only host commands. It requires `allow_write`, `allow_git`, and `allow_tests`; commands and repository code run with the user's account privileges, so use only a repository you trust. Active-checkout edits stay untouched and are excluded from the new branch. Direct mode defaults to one implementation task and a 600-second per-operation timeout; use `--direct-test-target tests/test_file.py` to scope automatic QA. Shell interpretation is disabled, but this is not a security sandbox.
- `--direct-checkout` remains an explicit alias for the default active-checkout behavior. Workforce stays on the current branch and does not create a branch. `--direct-worktree` remains available as a separate opt-in mode.
- Deterministically classified analysis-only requests (for example, “inspect only; do not make changes”) receive read-only tools and skip test/stage/commit operations, even when write permissions are enabled.
- Checkpoints, tasks, messages, approvals and run outputs are stored in PostgreSQL, scoped by repository. Legacy SQLite state is migrated on first startup. `workforce checkpoints` lists checkpoint records; continue context with `workforce run --direct-checkout --resume-checkpoint CHECKPOINT_ID "follow-up"`.
- `workforce run --publish-branch "..."` explicitly creates a local `workforce/<UUID>` source branch only after all tasks pass QA and review. It does not switch checkout, merge, or push. Use only a clean disposable repository until independent security review; StockMindAI and sensitive/production repositories are not security-certified.
- `workforce approve TASK_ID` / `reject TASK_ID` records a human decision.
- `workforce config` shows configuration; `workforce config set FIELD VALUE` changes a setting.
- `workforce stop` requests cooperative cancellation; an in-progress blocking call is not immediately interrupted. `workforce recover RUN_ID` manually abandons a run after the operator verifies its process and children have stopped; it does not resume a workflow.

See the [documentation index](docs/readme.md) for installation, CLI, model configuration, employee roster, architecture, security and the [Phase 2 acceptance report](docs/reports/final-acceptance-report.md). The acceptance decision is **NOT READY**.

## Verification

Run `pytest`. Offline integration tests may mock the sandbox backend and do not demonstrate isolation. One live end-to-end Ollama workflow and CLI run passed on a disposable repository using the local Docker image; broader security/revision reliability is unverified. Read the [Phase 2 acceptance report](docs/reports/final-acceptance-report.md) before use.
