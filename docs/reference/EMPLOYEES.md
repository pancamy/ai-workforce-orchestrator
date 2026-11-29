# Employee reference

The workforce defines eleven role identities in [the employee registry](../../src/workforce/employees.py). They share the configured Ollama model; the identities supply different instructions and tool allowlists, not separate models or independent guarantees of expertise. Run `workforce employees` to display the registry.

**Current execution status:** the autonomous graph is unconditionally blocked before planning because no validated isolation backend exists. The behavior described below is implemented workflow logic, not an available autonomous service. Do not connect StockMindAI or a production or sensitive repository. See [security boundaries](SECURITY.md) and [model configuration](../guides/MODEL_CONFIGURATION.md).

## Roster and registered tools

| ID | Role and intended responsibility | Registered tools |
| --- | --- | --- |
| `director` | AI Director: plan and delegate tasks, manage dependencies and report evidence. | `plan`, `message`, `review` |
| `software_architect` | Software Architect: inspect architecture and propose designs and interfaces. | `read_file`, `list_files`, `message` |
| `python_developer` | Python Developer: implement minimal Python changes and run focused tests. | `read_file`, `list_files`, `write_file`, `run_tests`, `git_status`, `git_commit`, `message` |
| `data_engineer` | Data Engineer: pipelines, schemas, validation and migration safety. | `read_file`, `list_files`, `write_file`, `run_tests`, `message` |
| `ml_engineer` | Machine Learning Engineer: model code and reproducibility. | `read_file`, `list_files`, `write_file`, `run_tests`, `message` |
| `quant_researcher` | Quantitative Researcher: numerical correctness, assumptions and tests. | `read_file`, `list_files`, `write_file`, `run_tests`, `message` |
| `qa_engineer` | QA Engineer: authorized tests and reproducible regression evidence. | `read_file`, `list_files`, `run_tests`, `message` |
| `devops_engineer` | DevOps Engineer: build, CI and environment changes. | `read_file`, `list_files`, `write_file`, `run_tests`, `message` |
| `code_reviewer` | Code Reviewer: correctness, maintainability and test coverage; report findings. | `read_file`, `list_files`, `git_diff`, `run_tests`, `message` |
| `security_reviewer` | Security Reviewer: security and permission-boundary risks. | `read_file`, `list_files`, `git_diff`, `message` |
| `model_evaluator` | Model Evaluator: model behavior, datasets and reproducible metrics. | `read_file`, `list_files`, `run_tests`, `message` |

Role instructions include restrictions such as no production-data mutation and no unapproved model training or promotion. These are instructions to the model, not an independent sandbox or a guarantee of compliance.

## How roles are used

- The separate `Director` planner asks for one to three tasks, but validates and accepts one to five. Roles must be in the registry and cannot be `director`; dependencies must refer to earlier tasks. The Director's registered `plan` and `review` labels are not generic employee-dispatch tools.
- An assigned employee uses a bounded model-driven loop, requesting at most one tool per turn. `done` ends the loop; a nonempty summary yields an agent-level `completed` status, not proof that the task passed workflow review and QA. Exhausting `max_agent_steps` yields `budget_exhausted` if no completion is returned.
- With a database attached, employee agents additionally have `remember` and `share_knowledge`; `message` requires a database, a registered recipient and nonempty content. Recent knowledge and task messages are included as untrusted context. Without a database these memory tools are unavailable and messages are rejected.
- The intended workflow performs a separate model review using the Code Reviewer instructions and runs QA directly through `run_tests`; it does not start independent reviewer and QA agents for those stages. Review, QA and commit conditions determine task completion. Task execution is serial regardless of `max_concurrency`.

## Tools and permissions

`list_files` and `read_file` inspect authorized workspace paths; `write_file` writes UTF-8 content; `run_tests` invokes pytest; `git_status`, `git_diff` and `git_commit` expose limited Git operations; `message` records a task-linked message. The graph also uses `git_stage` internally, but it is not an employee tool. There is no general shell or merge tool.

Tool registration is not permission to act: `allow_read` defaults to true, while `allow_write`, `allow_git` and `allow_tests` default to false. File operations have path and byte restrictions; Git and pytest also hit the unconditional isolation gate. Worktrees are not a sandbox, and direct file tools are not a complete security boundary. See [security boundaries](SECURITY.md) for limitations.

## Observed live behavior

In the opt-in synthetic live test using `qwen2.5-coder:3b`, the Software Architect successfully called `list_files`, but returned `budget_exhausted` after four actions rather than completing; the test failed its completion assertion. This was the **agent step limit**, not evidence that the shared workflow model-call or requested-token budget was exhausted. A separate disposable-repository acceptance test confirmed that the isolation gate blocked the graph before planning and repository operations. These observations do not establish reliable autonomous completion. See [the live test](../../tests/test_phase2_live.py).