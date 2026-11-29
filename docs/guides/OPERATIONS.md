# First-time operations

1. Install the package and local model; verify with `workforce start`.
2. Run `workforce employees` to see the role directory and tool scopes.
3. Repository execution is disabled pending a validated sandbox. `workforce run "..."` records a failed run rather than running Git or pytest.
4. `workforce stop` requests cooperative cancellation at graph and agent boundaries. Blocking model calls are not interrupted.
5. After a crash, inspect `workforce status`; `workforce recover RUN_ID` abandons the active record only after manual confirmation that its owner and child processes have stopped. It does not resume the work.
6. Do not connect StockMindAI or a real project while the unresolved security and workflow limitations remain.

## Employee directory

AI Director, Software Architect, Python Developer, Data Engineer, Machine Learning Engineer, Quantitative Researcher, QA Engineer, DevOps Engineer, Code Reviewer, Security Reviewer, and Model Evaluator. All share one configured local model; their role instructions and tool permissions differ. Role definitions and executions are persistent/auditable through task and event records.

## Current limitations

- A synthetic live Ollama inference succeeded; autonomous live-model execution is not yet verified.
- Integration tests use disposable repositories, a mocked model and a deliberately mocked isolation gate. They are not sandbox tests. StockMindAI was intentionally not inspected.
- Initial release serializes tasks (max concurrency setting is reserved but not yet used for parallel execution).
- No background worker, automatic merge, model training, external retrieval, embeddings/RAG, or checkpoint resume is implemented. Cancellation is cooperative; no blocking call is forcibly terminated. See [security boundaries](../reference/SECURITY.md).
- Agent messages are persisted when used, but the current graph does not yet expose an interactive event stream.
- Review and execution depend on the local model following the JSON contract; malformed output fails closed.
