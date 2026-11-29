# Architecture

- **CLI** (`workforce.cli`): Typer commands and Rich reports; reads config and constructs injected services.
- **Provider** (`workforce.llm`): Ollama-backed model provider, availability checks, strict JSON parsing. Provider protocol allows deterministic test doubles in tests.
- **Director / employees**: Director plans a maximum of five dependency-ordered tasks. Eleven distinct role definitions have scoped tool capabilities and identity-specific instructions. Agents perform bounded observe/act loops and report tool evidence.
- **Orchestrator** (`workforce.graph`): LangGraph plans and executes work, records review and QA stages, and produces a report. Tasks run sequentially under the concurrency limit of one by default. Dependencies are checked before assignment. Review and QA are performed inline; the graph's review and QA nodes primarily record stage events rather than running independent agents.
- **Tools** (`workforce.tools`): descriptor-relative direct file operations and bounded reads/writes. Git and pytest are blocked pending validated isolation; there is no general shell tool.
- **Isolation** (`workforce.isolation`): unconditional fail-closed gate, not a sandbox. The existing worktree code cannot execute until a validated backend replaces the gate.
- **State** (`workforce.database`): SQLite task, message, approval, event, run lock, cancellation request and final run report history. Manual abandonment releases a stale lock; workflow resume is not implemented.
- **Connector**: project path and capabilities are user-configured; target files are not included in the Workforce and never discovered implicitly.

## Flow

The intended flow sends an objective to the Director, persists tasks and executes them with review and QA. In the current production path, the isolation gate stops the flow before planning. Some tests bypass the gate solely to exercise the existing logic on trusted disposable repositories. This does not establish sandbox safety.
