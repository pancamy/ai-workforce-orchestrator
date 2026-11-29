# Phase 1 Core Report

## Status: incomplete — not approved for autonomous use

This is a functioning prototype, not a complete or secure autonomous workforce. **Do not connect it to StockMindAI or any sensitive or production repository.** The most serious blocker is that executing repository code is not sandboxed and can bypass all application-level restrictions and approval gates. The implementation and tests do not establish the requested security guarantees. StockMindAI was not inspected, configured, trained, or modified during this work.

## Implemented components

- Ollama provider with loopback-only origin validation, disabled proxy/redirect handling, exact model availability checks, explicit context/output limits, bounded input/output bytes, and fail-closed JSON parsing. The endpoint must be trusted: a local server or cloud-backed model could still forward data.
- LangGraph workflow with Director-generated plans of up to five tasks, ordered dependencies, serial worktree execution, role-scoped tool use, model-based code review, pytest QA, bounded agent steps/revisions, task-linked messages and summary output. Reviewer approval must be a JSON boolean `true`; malformed responses and employee exceptions fail closed.
- Eleven role definitions, with role-specific prompts and tools. Model-backed execution is used for assigned employees; review uses a separate model call. The QA stage invokes a tool directly rather than running an independent QA agent.
- SQLite tasks, approvals, messages, audit events, bounded individual and shared knowledge, and recipient-specific message retrieval. The database is created with mode 0600. Data is not encrypted.
- Explicit Git repository connector; per-task branches and worktrees; direct file read/write, listing, Git status/diff/stage/commit and pytest tools. Changes are never automatically merged. Direct writes block certain sensitive filenames.
- Typer/Rich command interface, local configuration, readiness checks, and best-effort CPU/physical memory detection. Inference is serial; hardware detection currently reports resources rather than automatically deriving safe resource limits.
- Human approval records for manual QA acknowledgment. Acceptance does **not** mark automated QA as passed or merge a branch.

## Architecture and project structure

The Python package lives under `src/workforce/`: `config.py` and `hardware.py` configure the runtime; `llm.py` provides Ollama; `employees.py` and `agent.py` define and execute roles; `director.py` and `graph.py` plan and orchestrate; `database.py` stores state and knowledge; `connector.py`, `git_worktree.py`, and `tools.py` provide repository and tool operations; `cli.py` exposes the terminal interface. Pydantic contracts are in `schemas.py`. Tests are in `tests/`; documentation is grouped under `docs/guides/`, `docs/reference/`, and `docs/reports/`. The detailed requested source-code directory decomposition has not been implemented; the existing modules remain a flat package.

## Configuration and CLI

Install Python 3.11+, Git, and Ollama; create a virtual environment and install this package with its development dependencies, as described in [the installation guide](../guides/INSTALLATION.md). Pull a trusted, locally running Ollama model. Configuration is stored at `~/.config/local-ai-workforce/config.toml` and state at `~/.local/state/local-ai-workforce/`. The default model is `qwen2.5-coder:3b`; the default endpoint is `http://127.0.0.1:11434`. Context, output tokens, byte limits, agent step/revision budgets, command timeout and file limits are configurable. `allow_write`, `allow_git`, and `allow_tests` default to false. Configure `project_path` explicitly and only for a trusted disposable test repository, inside a separately secured environment.

Commands: `workforce start`, `status`, `health`, `employees`, `tasks`, `run "objective"`, `approve TASK_ID`, `reject TASK_ID`, `report`, `config`, and `config set KEY VALUE`. `stop` is a no-op: there is no daemon or cross-process cancellation. `report` displays persisted events; it does not persist complete final run reports. Approvals record decisions only; they do not execute privileged actions.

## Preliminary verification

- Automated development tests: **79 passed**. The integration test uses a disposable Git repository and a scripted mock model, and checks a worktree branch, commit, test evidence, review messages and unchanged original checkout.
- Ruff: **all checks passed** for `src/workforce` and `tests`. VS Code diagnostics found no errors in changed implementation files.
- Local Ollama availability and a real synthetic JSON inference were verified with `qwen2.5-coder:3b`. The prompt contained no project content. A full live-model autonomous development run was **not** performed.
- CLI help was verified from the source tree. The workspace virtual environment did not have this project installed as a package; use the documented editable installation to obtain the `workforce` command.

## Known limitations and remaining work

1. **Security:** pytest executes arbitrary repository/agent-generated code with the user's permissions; Git hooks and filters can also execute code. There is no OS sandbox, network isolation, or enforcement of production-data/model/deletion approvals for these subprocesses. File checks are subject to symlink races. Read access may expose secrets to the model. Review policy, isolate subprocesses and restrict filesystem/network access before any real use.
2. **Recovery and control:** no persistent workflow checkpoint/resume, per-task deadline, cross-process stop, daemon, scheduler, task priority, or crash recovery. Persisted running tasks may require manual intervention after interruption. Model and subprocess timeouts exist but are not an overall workflow deadline.
3. **Workflow quality:** review and QA graph nodes mostly record stage events; actual review and QA are inline. QA is not an independent LLM agent. No general discussion or conflict-resolution protocol, task reprioritization, or robust multi-agent coordination. There is no guaranteed post-review revision followed by a fresh review and QA for every outcome beyond the bounded loop. A failed or unreviewed task must not be interpreted as completed.
4. **Resource management:** hardware is detected but not used to select resource limits, model, or concurrency; execution is always serial. Input size is byte-limited, not accurately token-counted, and there is no aggregate workflow token budget or MLX backend.
5. **Tools and policy:** no general controlled terminal, standalone Python executor, static analysis, log inspection, documentation generation, or protected-operation approval executor. Direct tool allowlists are not a security sandbox. Audit records are not a tamper-proof complete transcript; reports and artifacts are not fully managed.
6. **Agent state:** individual/shared knowledge is basic recent-entry retrieval, not indexed semantic knowledge, role-specific schema validation, or a full durable employee lifecycle. There is no prompt-injection isolation guarantee.
7. **Testing:** live model behavior varies and has not been validated through the complete lifecycle; the existing tests do not demonstrate crash recovery, security against adversarial code, model-cloud prevention, actual resource caps, or the requested production approval guarantees. Test concurrent runs, interruption/restart, long-running model failures, adversarial paths/hooks/tests, token and memory pressure, and real approval enforcement in an isolated environment before acceptance.

These are outstanding definition-of-done items, not optional post-completion improvements.
