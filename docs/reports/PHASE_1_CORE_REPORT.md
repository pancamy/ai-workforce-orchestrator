# Phase 1 Core Report

## Status: incomplete — not approved for autonomous use

This is a prototype, not a complete or secure autonomous workforce. **Do not connect it to StockMindAI or any sensitive or production repository.** Repository execution and autonomous runs are now blocked unconditionally until a validated isolation backend exists. This is a fail-closed gate, not a sandbox or completion of Phase 1. StockMindAI was not inspected, configured, trained, or modified during this work.

## Implemented components

- Ollama provider with loopback-only origin validation, disabled proxy/redirect handling, exact model availability checks, explicit context/output limits, bounded input/output bytes, and fail-closed JSON parsing. The endpoint must be trusted: a local server or cloud-backed model could still forward data.
- LangGraph workflow design with Director-generated plans of up to five tasks, ordered dependencies, serial worktree execution, role-scoped tool use, model-based code review, pytest QA, bounded agent steps/revisions, task-linked messages and summary output. This flow is blocked in production by the isolation gate. Reviewer approval must be a JSON boolean `true`; truncated diffs, malformed responses and employee exceptions fail closed. QA worktree or commit changes invalidate the result.
- Eleven role definitions, with role-specific prompts and tools. Model-backed execution is used for assigned employees; review uses a separate model call. The QA stage invokes a tool directly rather than running an independent QA agent.
- SQLite tasks, approvals, messages, audit events, bounded individual and shared knowledge, and recipient-specific message retrieval. The database is created with mode 0600. Data is not encrypted.
- Explicit Git repository connector and direct descriptor-relative file operations with no-follow checks. Git/worktree and pytest subprocesses are blocked; there is no merge tool. File writes are not atomic and the direct operations are not a complete security boundary.
- Typer/Rich command interface, readiness checks, CPU/physical memory detection, coarse hardware-based default context, and per-run model call/requested-capacity budgets. These are not measurements of actual token usage or enforced memory ceilings. Inference is serial.
- Persistent single-run lock, report and cancellation request. Cancellation is cooperative; it does not interrupt blocking calls. Manual recovery abandons a run after explicit confirmation; there is no workflow resume.
- Human approval records for manual QA acknowledgment. Acceptance does **not** mark automated QA as passed or merge a branch.

## Architecture and project structure

The Python package lives under `src/workforce/`: `config.py` and `hardware.py` configure the runtime; `llm.py` provides Ollama; `employees.py` and `agent.py` define and execute roles; `director.py` and `graph.py` plan and orchestrate; `database.py` stores state and knowledge; `connector.py`, `git_worktree.py`, and `tools.py` provide repository and tool operations; `cli.py` exposes the terminal interface. Pydantic contracts are in `schemas.py`. Tests are in `tests/`; documentation is grouped under `docs/guides/`, `docs/reference/`, and `docs/reports/`. The detailed requested source-code directory decomposition has not been implemented; the existing modules remain a flat package.

## Configuration and CLI

Install Python 3.11+, Git, and Ollama; create a virtual environment and install this package with its development dependencies, as described in [the installation guide](../guides/INSTALLATION.md). Pull a trusted, locally running Ollama model. Configuration is stored at `~/.config/local-ai-workforce/config.toml` and state at `~/.local/state/local-ai-workforce/`. The default model is `qwen2.5-coder:3b`; the default endpoint is `http://127.0.0.1:11434`. Context, output tokens, byte limits, agent step/revision budgets, command timeout and file limits are configurable. `allow_write`, `allow_git`, and `allow_tests` default to false. Configure `project_path` explicitly and only for a trusted disposable test repository, inside a separately secured environment.

Commands: `workforce start`, `status`, `health`, `employees`, `tasks`, `run "objective"`, `stop`, `recover RUN_ID`, `approve TASK_ID`, `reject TASK_ID`, `report`, `config`, and `config set KEY VALUE`. `run` currently fails closed. `stop` requests cooperative cancellation; `recover` is manual abandonment, not resume. `report` displays persisted events; final reports are also stored with run records. Approvals record decisions only; they do not execute privileged actions.

## Preliminary verification

- Automated development tests: **148 passed**. Tests use disposable repositories and mocks. The legacy workflow integration tests deliberately mock the safety gate, so they do not validate isolation. Separate tests check that Git, pytest and the graph fail closed without starting repository subprocesses.
- Ruff: **all checks passed** for `src/workforce` and `tests`. VS Code diagnostics found no errors in changed implementation files.
- Local Ollama availability and a real synthetic JSON inference were verified with `qwen2.5-coder:3b`. The prompt contained no project content. A full live-model autonomous development run was **not** performed.
- CLI help was verified from the source tree. The workspace virtual environment did not have this project installed as a package; use the documented editable installation to obtain the `workforce` command.

## Known limitations and remaining work

1. **Security:** there is no OS sandbox, network isolation, or enforcement of protected-operation approvals for repository subprocesses; they are therefore blocked. Direct file operations are not a full sandbox and read access may expose secrets. Implement isolation and independently verify adversarial code, Git hooks/filters, secrets, network, process and metadata boundaries before enabling execution.
2. **Recovery and control:** no checkpoint/resume, per-task deadline, daemon, scheduler or task priority. Cancellation is cooperative; manual stale-run abandonment requires verifying the process and children have stopped. Persisted tasks may require manual intervention. Model and subprocess timeouts are not an overall workflow deadline.
3. **Workflow quality:** review and QA graph nodes mostly record stage events; actual review and QA are inline. QA is not an independent LLM agent. No general discussion or conflict-resolution protocol, task reprioritization, or robust multi-agent coordination. There is no guaranteed post-review revision followed by a fresh review and QA for every outcome beyond the bounded loop. A failed or unreviewed task must not be interpreted as completed.
4. **Resource management:** hardware selection is a rough physical-memory heuristic, not a runtime memory cap. Execution is always serial. Input size is byte-limited, not accurately token-counted; aggregate requested-capacity budgets are not actual token accounting. No MLX backend.
5. **Tools and policy:** no general controlled terminal, standalone Python executor, static analysis, log inspection, documentation generation, or protected-operation approval executor. Direct tool allowlists are not a security sandbox. Audit records are not a tamper-proof complete transcript; reports and artifacts are not fully managed.
6. **Agent state:** individual/shared knowledge is basic recent-entry retrieval, not indexed semantic knowledge, role-specific schema validation, or a full durable employee lifecycle. There is no prompt-injection isolation guarantee.
7. **Testing:** live model behavior varies and has not been validated through the complete lifecycle; the existing tests do not demonstrate crash recovery, security against adversarial code, model-cloud prevention, actual resource caps, or the requested production approval guarantees. Test concurrent runs, interruption/restart, long-running model failures, adversarial paths/hooks/tests, token and memory pressure, and real approval enforcement in an isolated environment before acceptance.

These are outstanding definition-of-done items, not optional post-completion improvements.
