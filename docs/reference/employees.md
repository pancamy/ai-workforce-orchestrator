# Employee reference

The workforce defines eleven role identities in [the employee registry](../../src/workforce/core/employees.py). They share the configured Ollama model; the identities supply different instructions and tool allowlists, not separate models or independent guarantees of expertise. Run `workforce employees` to display the registry.

**Current execution status:** the graph can execute against a configured digest-pinned Docker image and disposable Git repository. One Python bug-fix flow passed live; other employee roles and broad reliability have not been independently acceptance-tested. Do not connect StockMindAI or production/sensitive repositories. See [security boundaries](security.md) and [model configuration](../guides/model-configuration.md).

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
- An assigned employee requests at most one tool per turn. The default `max_agent_steps=0` removes the per-employee step cap; an explicitly configured positive cap still yields `budget_exhausted` when reached. The CLI's shared model-call and requested-capacity budgets still apply. `done` with a nonempty summary yields agent-level `completed`, not proof that workflow review and QA passed. An unbudgeted direct agent call with no step cap can loop indefinitely.
- With a database attached, employee agents additionally have `remember` and `share_knowledge`; `message` requires a database, a registered recipient and nonempty content. Recent knowledge and task messages are included as untrusted context. Without a database these memory tools are unavailable and messages are rejected.
- The intended workflow performs a separate model review using the Code Reviewer instructions and runs QA directly through `run_tests`; it does not start independent reviewer and QA agents for those stages. Review, QA and commit conditions determine task completion. Task execution is serial regardless of `max_concurrency`.

## Tools and permissions

`list_files` and `read_file` inspect authorized workspace paths; `write_file` writes UTF-8 content; `run_tests` invokes pytest; `git_status`, `git_diff` and `git_commit` expose limited Git operations; `message` records a task-linked message. The graph also uses `git_stage` internally, but it is not an employee tool. There is no general shell or merge tool.

Tool registration is not permission to act: `allow_read` defaults to true, while `allow_write`, `allow_git` and `allow_tests` default to false. Git and pytest actions use the configured digest-pinned container; direct file operations run against the private sanitized snapshot. This is defense-in-depth, not independent security certification. See [security boundaries](security.md).

## Observed live behavior

Earlier opt-in tests observed repeated file reads and budget exhaustion. A bounded loop guard and edit-recovery path now allow an implementation change to be handed to the independent review/QA gates. One local-model disposable calculator repair passed QA/review/commit through both graph and CLI. This is one scenario only; other employees and revision paths are not verified. See [the live tests](../../tests/test_phase2_live.py).