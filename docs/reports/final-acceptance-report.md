# Phase 2 final acceptance report

## Decision: LIMITED DISPOSABLE PREVIEW — NOT APPROVED FOR STOCKMINDAI OR PRODUCTION

The production workflow can now run when a valid local Docker image, disposable Git project, model and explicit permissions are configured. **Do not connect to StockMindAI or use sensitive/production repositories.** One end-to-end disposable task passed, but independent security certification, general approval enforcement, role-wide reliability, recovery/resume and several requested criteria remain incomplete. StockMindAI was not inspected, configured, trained, or modified.

## Test evidence

- Offline regression on macOS arm64, Python 3.12.16: **358 passed, 13 skipped**. Skipped tests are opt-in model/Docker tests. Ruff and `git diff --check` passed. Coverage was not measured for this final state. Some offline integrations mock the Docker backend and are not security evidence.
- Docker Desktop live sandbox tests: **3 passed** on the locally built digest-pinned Python/Git/pytest image (`sha256:92c4a7bbb665593044388a6846bc849f20a27caae1f5329489c2e9a3adc795d6`). They covered Git init/branch/stage/commit/diff, pytest mutation export, a malicious host Git hook not firing, a host sentinel remaining inaccessible, attempted root write denied, network probe denied, timeout and cleanup. No Docker container was left running. These probes are not an independent security audit.
- End-to-end live Graph acceptance with `qwen2.5-coder:3b`: **1 passed**. Director plan normalized to one Python implementation task; the agent read/fixed `calculator.py`, Git stage/commit ran inside the container on a `workforce/<UUID>` branch, QA passed **2 tests**, reviewer approved, and the original source checkout HEAD/content stayed unchanged. Observed duration: approximately **28 seconds**, 6 model calls in this run.
- End-to-end live CLI acceptance using the actual `workforce run` command and a temporary HOME/config/state directory: **1 passed** after QA was run before review so test evidence could inform the reviewer. The CLI persisted a completed run/task, used sandbox Git/pytest and committed to a task branch; the original checkout HEAD stayed unchanged. QA passed **1 test**. Observed duration: approximately **29–32 seconds**. This is one successful sample, not a benchmark or universal reliability guarantee.
- User-observed CLI workflow after correcting PATH completed run `8e31b390-1cab-40a6-ac3a-f3c33d8651a2` on their disposable calculator. The task is persisted as completed with review/QA pass; the disposable source checkout retains its original intentional defect because edits and commit stayed in the private workforce snapshot. Earlier failed attempts remain visible in task/event history.
- Earlier model attempts did repeat `read_file`/`list_files`, use invalid dependencies, and spend workflow budgets. The current bounded planner retry, title dependency parsing, focused-plan consolidation, exact tool schemas and loop-recovery edit path improved the tested case. Repeated actions are guarded; successful code edits are handed to mandatory review and QA. Other tasks/models may still fail.
- Tested with mocks: timeout propagation, missing model, malformed JSON, request budget exhaustion, per-role direct tool denials, bounded agent steps, and CLI errors. Timeout timing, Ollama process termination, and real per-role model reliability remain unverified.
- Database tests cover persisted tasks, messages, memory, process contention on the run lock, transaction rollback on process termination, cancellation requests and manual abandonment. They do not establish power-loss safety, checkpoint/resume, or correct conflict resolution for competing writes.
- Direct-file adversarial tests cover path traversal, symlinks, protected filenames and hard links. Sandbox live tests cover specific container restrictions and hook exclusion. **NOT VERIFIED:** Docker/kernel/VM escape resistance, all network egress paths, malicious image supply chain, all archive/same-user races, and independent security audit.
- CLI tests exercise commands using temporary state and mocks; the live CLI run passed on one disposable repository. Approval commands are atomic manual-QA records, not general pre-action protected-operation approval. Stop is cooperative, not immediate process termination.

## Performance observations

Prior synthetic probes had cold/warm LLM response times ranging from 0.231–15.480 s; these are not benchmarks. The successful live workflow/CLI task each took about 28–29 s and used 6 model calls in the Graph sample. Actual token use, Ollama model memory, contention, concurrency, and repeatability were not measured. Graph execution is serial; requested-capacity budgets are not actual token or RAM measurements.

Each sandbox Git/pytest transaction launches a short-lived named Docker container, transfers the private snapshot through bounded input/output, validates/imports results, then removes that container. Container create/delete activity per operation is expected; completed containers should not remain in `docker ps -a`. Agent/tool loops can increase the number of operations; earlier failed attempts did so, while the latest user run completed.

## Defects reproduced and changes

1. JSON parser accepted non-standard `NaN`/`Infinity`: now rejects them, with regression tests.
2. CLI classified an empty or missing task-results list as successful: now fails closed; regression test no longer expects failure.
3. Approval commands could update approvals, task and events separately or affect unsuitable task states: now use one SQLite transaction, require a pending approval task and no active run, and do not claim manual QA is automated QA. Tests cover rollback and competing decisions.
4. Director produced title-based and invalid dependencies in live attempts; exact earlier-title references are now validated and invalid plans receive at most two retries. Focused changes with a single implementation role consolidate into one task because review/QA are workflow stages.
5. Employee repeated tool loops are guarded; one targeted LLM recovery edit is allowed after a repeated successful file read. No-op writes do not count as changes. Changed files never bypass the workflow's independent code-review and QA gates.

## Acceptance criteria

| Criterion | Result | Evidence / blocker |
| --- | --- | --- |
| Actual local LLM inference | PASS, narrow | Synthetic inference and live disposable task with Ollama `qwen2.5-coder:3b`. |
| All critical employees execute tasks | NOT VERIFIED | Python Developer executed the live fix; other roles were not individually acceptance-tested live. |
| Director delegates and consolidates | PARTIAL | One live plan was consolidated to an implementation task; multi-role business workflows remain unverified. |
| Agent communication | PARTIAL | SQLite messages and recipient retrieval tested with mocks; actual collaboration/conflict resolution unverified. |
| Persistent memory | PARTIAL | Individual/shared records survive reopen; semantic quality and live integration unverified. |
| Development tools | PARTIAL | Direct file read/write, container Git and pytest are exercised; no general shell or general Python tool. |
| Git isolation | PARTIAL | Live isolated task branch and commit passed; no merge/push, source checkout remained unchanged, hook sentinel stayed untouched. Not independently audited. |
| Autonomous disposable maintenance | PASS, narrow | One real LLM bugfix lifecycle passed via Graph and CLI. |
| QA detects real defects | PASS, narrow | Precheck failed on the known defect; post-fix sandbox pytest passed 1–2 tests. |
| Reviewer identifies problematic changes | PASS, narrow | One live model review approved the passing disposable fix; rejection path live unverified. |
| Revision cycles | NOT VERIFIED | No live case required a reviewer/QA revision after the loop-recovery edit. |
| Security restrictions | PARTIAL / NOT VERIFIED | Container probes passed, hooks suppressed, source `.git` not transferred. No independent audit or proof against VM/kernel/image attacks. |
| Approval workflows | PARTIAL / NOT VERIFIED | Atomic manual QA acknowledgment tested; protected operations are not generally approval-gated. |
| Restart preserves state | PARTIAL | SQLite state/lock persistence tested; interrupted workflow resume absent. |
| CLI | PASS, narrow | Actual `workforce run` completed one sandboxed disposable task; other commands tested separately. |
| End-to-end acceptance | PASS, narrow | One disposable Python repair completed through actual local LLM, QA, review, and isolated commit. Repeated-task/revision acceptance remains. |

## Handover and next steps

See [installation](../guides/installation.md), [CLI](../guides/cli-guide.md), [model configuration](../guides/model-configuration.md), [employees](../reference/employees.md), [architecture](../reference/architecture.md), [security](../reference/security.md), [troubleshooting](../guides/troubleshooting.md), and the explicitly deferred [StockMindAI connection guide](../guides/stockmindai-connection-guide.md). The package is a standalone Python application and does not require Copilot to invoke; it is not operationally accepted.

The configured sandbox now enables disposable experimental runs. Before any StockMindAI/production connection: obtain an independent security review of Docker/VM and archive boundaries; add general approval enforcement for protected operations; implement checkpoint/resume and task deadlines; test more roles, real revision/rejection/cancellation cases, hostile archives and repositories; assess model data handling; and repeat acceptance on representative disposable tasks. Do not infer production readiness from a single passing task.