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

- Within an assigned task, an employee can request focused, read-only consultations from other employees. The specialist response is saved on the same task and returned to the original employee, which resumes work with the discussion in context. `WORKFORCE_MAX_CONSULTATIONS_PER_TASK` defaults to 3 (range 0–10); specialist turns cannot write files or execute commands/tests. Final discussion synthesis is labeled as model-generated context and cannot override task completion, independent review, or QA evidence. This is bounded consultation, not autonomous debate without limits.

- A local Ollama live disposable workflow and CLI task succeeded: calculator bug fixed, pytest passed, reviewer approved, and a commit stayed in a private `workforce/*` snapshot branch. One successful task is not a general reliability guarantee.
- Three live sandbox tests passed for source isolation, Docker-network-disabled probes, Git branch/commit, pytest mutation export, hook suppression and cleanup. Some offline integrations mock the sandbox backend and are not security tests. StockMindAI was intentionally not inspected.
- Initial release serializes tasks (max concurrency setting is reserved but not yet used for parallel execution).
- Automatic model-weight training/fine-tuning, external retrieval, and embeddings/RAG are not implemented. `WORKFORCE_AUTO_TRAIN=enabled` stores project-scoped context and captures code examples only after review, QA, and commit; `disabled` turns off this automatic capture. `workforce model-training export` manually exports verified examples to train/validation JSONL once the minimum count is met. This is data preparation, not model training or activation; run a compatible trainer and evaluate/promote a candidate separately. `workforce learning train [CHECKPOINT_ID]` imports checkpoint summaries into contextual memory only. Checkpoints, reports, tasks, and messages are stored in PostgreSQL in Docker. History is untrusted evidence; current instructions take precedence. Inspect or erase the current project's examples and checkpoints with `workforce learning status` / `workforce learning forget`. Cancellation is cooperative; no blocking call is forcibly terminated. The sandbox is not independently audited and has no general approval execution pathway. See [security boundaries](../reference/security.md).
- Agent messages are persisted when used, but the current graph does not yet expose an interactive event stream.
- Review and execution depend on the local model following the JSON contract; malformed output fails closed.
