# First-time operations

1. Install the package and local model; verify with `workforce start`.
2. Run `workforce employees` to see the role directory and tool scopes.
3. Create a disposable Git repository with a small, failing or missing test task. Configure its absolute path and enable only the required tools.
4. Run `workforce run "..."`; monitor with task/event reports and inspect each retained `workforce/*` branch. The CLI is synchronous, so progress output is limited to final report and persisted events.
5. Confirm that the code reviewer and QA evidence are present, run tests yourself, and merge manually if appropriate.
6. Do not connect StockMindAI or a real project while the unresolved security and workflow limitations remain.

## Employee directory

AI Director, Software Architect, Python Developer, Data Engineer, Machine Learning Engineer, Quantitative Researcher, QA Engineer, DevOps Engineer, Code Reviewer, Security Reviewer, and Model Evaluator. All share one configured local model; their role instructions and tool permissions differ. Role definitions and executions are persistent/auditable through task and event records.

## Current limitations

- A synthetic live Ollama inference succeeded; autonomous live-model execution is not yet verified.
- The integration test uses a disposable repository and a mocked model. StockMindAI was intentionally not inspected.
- Initial release serializes tasks (max concurrency setting is reserved but not yet used for parallel execution).
- No background worker, cancellation, automatic merge, model training, external retrieval, or embeddings/RAG is implemented. Test execution is not sandboxed and can bypass tool restrictions; see [security boundaries](../reference/SECURITY.md).
- Agent messages are persisted when used, but the current graph does not yet expose an interactive event stream.
- Review and execution depend on the local model following the JSON contract; malformed output fails closed.
