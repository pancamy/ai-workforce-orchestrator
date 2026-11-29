# First-time operations

1. Install the package/model, build the local sandbox image, and set its digest-pinned ID; verify with `workforce start` and `workforce health`.
2. Run `workforce employees` to see the role directory and tool scopes.
3. Configure a **disposable** Git repository and explicitly enable the minimum required read/write/Git/test permissions. Run a focused task and inspect task status, report, isolated branch and QA/review evidence.
4. `workforce stop` requests cooperative cancellation at graph and agent boundaries. Blocking model calls are not interrupted.
5. After a crash, inspect `workforce status`; `workforce recover RUN_ID` abandons the active record only after manual confirmation that its owner and child processes have stopped. It does not resume the work.
6. Do not connect StockMindAI, a production, or sensitive project; independent security review and protected-operation approvals remain incomplete.

## Employee directory

AI Director, Software Architect, Python Developer, Data Engineer, Machine Learning Engineer, Quantitative Researcher, QA Engineer, DevOps Engineer, Code Reviewer, Security Reviewer, and Model Evaluator. All share one configured local model; their role instructions and tool permissions differ. Role definitions and executions are persistent/auditable through task and event records.

## Current limitations

- A local Ollama live disposable workflow and CLI task succeeded: calculator bug fixed, pytest passed, reviewer approved, and a commit stayed in a private `workforce/*` snapshot branch. One successful task is not a general reliability guarantee.
- Three live sandbox tests passed for source isolation, Docker-network-disabled probes, Git branch/commit, pytest mutation export, hook suppression and cleanup. Some offline integrations mock the sandbox backend and are not security tests. StockMindAI was intentionally not inspected.
- Initial release serializes tasks (max concurrency setting is reserved but not yet used for parallel execution).
- No background worker, automatic merge, model training, external retrieval, embeddings/RAG, or checkpoint resume is implemented. Cancellation is cooperative; no blocking call is forcibly terminated. The sandbox is not independently audited and has no general approval execution pathway. See [security boundaries](../reference/SECURITY.md).
- Agent messages are persisted when used, but the current graph does not yet expose an interactive event stream.
- Review and execution depend on the local model following the JSON contract; malformed output fails closed.
