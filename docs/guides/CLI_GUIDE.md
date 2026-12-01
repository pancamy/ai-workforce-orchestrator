# CLI guide

By default, `workforce run` operates in the configured active checkout and branch, without creating a branch or worktree. This is host execution with your account privileges—not a sandbox—and should only be used with a repository you trust. Mutating tasks require explicit write/Git/test permissions. Use `--sandbox` to opt into the digest-pinned Docker snapshot workflow. Neither successful probes nor this container are independently security-certified. Do not connect StockMindAI, production, or sensitive repositories. See [security boundaries](../reference/SECURITY.md).

## Install and check readiness

From the root of this Workforce repository on macOS, with Python 3.11+ and Git installed:

```sh
cp .env.example .env
docker compose up -d postgres
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev]'
```

Install and start Ollama separately, then pull a model that fits the machine. For example, on a machine with 8 GiB of memory, start with a small model:

```sh
ollama pull qwen2.5-coder:3b
workforce config set ollama_model qwen2.5-coder:3b
workforce start
workforce health
```

Build the container runtime using [the sandbox guide](SANDBOX_EKSPERIMENTAL.md), then set `sandbox_image` to the immutable ID output by `docker image inspect`. Set `project_path` only to a disposable Git repository and explicitly enable the required `allow_write`, `allow_git`, and `allow_tests` permissions.

`start` checks PostgreSQL, Ollama, and the sandbox image's Python, Git, and pytest runtime. `health` also reports detected resources and actual serial concurrency. Existing SQLite state is imported once to PostgreSQL on first connection and kept as a backup. These checks do **not** prove sandbox security or model quality. Both exit nonzero if required components are unavailable. Use `workforce --help` and `workforce COMMAND --help` for generated argument help. See [installation](INSTALLATION.md) and [troubleshooting](TROUBLESHOOTING.md).

## Commands

| Command | Current behavior |
| --- | --- |
| `workforce start` | Initialize local state and check Ollama/model availability. |
| `workforce status` | Show model and configured project, the active run or otherwise the latest run, cancellation request, pending-task count and pending-approval count. |
| `workforce health` | Check Ollama and Docker sandbox runtime; show database location, resources and concurrency. |
| `workforce employees` | List employee identities, roles and allowed tools. |
| `workforce tasks` | List persisted task IDs, statuses, roles and titles across runs. |
| `workforce report` | Show up to the 50 most recent events, oldest first within that window; task IDs and details are truncated in the display. This is not the stored workflow run report. |
| `workforce config` or `workforce config show` | Show the effective configuration. |
| `workforce config set KEY VALUE` | Validate a field and save the effective configuration to the user's config file. |
| `workforce run "OBJECTIVE"` | Use the configured active checkout and current branch. No branch or worktree is created. Mutations need explicit permissions; host execution is not sandboxed. |
| `workforce run "QUESTION OR REQUEST"` | Classify intent first. Conversation and follow-up questions answer without creating workflow tasks; code investigations use the existing read-only workflow; explicit changes use the existing execution workflow; test-only requests run only pytest. |
| `workforce run "Study this project" --sandbox --dynamic-analysis` | Opt into detected runtime tests for an investigation. Requires a digest-pinned sandbox image. Fixed Python/Node/Go/Rust/Maven/Gradle/.NET/PHP/Ruby/CMake profiles run in network-disabled temporary sandbox copies; mutations are discarded. Unsupported/missing runtimes are reported, not installed. |
| `workforce run "Study this project" --direct-checkout --dynamic-analysis` | Alternative: requires `allow_tests=true` and interactive y/n confirmation, then asks separately before each detected test profile runs directly in the configured checkout. Tests may change files, use credentials/network, or start processes; Workforce does not roll host effects back. Trusted repositories only. |
| `workforce run "Run tests" --direct-test-target tests/test_file.py` | For a test-only request, ask y/n before running the fixed pytest operation against the configured active checkout. An explicit `y` authorizes only this invocation even if `allow_tests=false`; it does not change saved config. Tests execute with user privileges and may write files. No planner, coding agent, branch, or source modification by Workforce is involved. |
| `workforce run "MESSAGE" --new-conversation` | Start a separate persistent conversation thread for the configured project (or general scope if no project is configured). |
| `workforce run "MESSAGE" --conversation-id ID` | Continue an exact thread; IDs from another project scope are rejected. Without either option, the latest thread in the current scope is continued. |
| `workforce conversations` | List stored conversation IDs and bounded summaries for the configured project scope. |
| `workforce forget-conversations --conversation-id ID` / `--all` | After confirmation, erase one thread or all conversation threads in the current project scope. This does not erase workflow runs, checkpoints, or project-learning records. |
| `workforce run "OBJECTIVE" --sandbox` | Explicitly snapshot the source and run task tools inside the configured container; source checkout and refs stay unchanged. |
| `workforce run "OBJECTIVE" --direct-worktree` | Explicit opt-in: create a linked `workforce/<UUID>` worktree in the configured repository and run Git, pytest, or an argv-only host command. Requires all three write/Git/test permissions. Existing active-checkout edits stay untouched and are excluded from the new branch. Each host command and test invocation asks for a fresh approval because it may access the network; shell interpretation is disabled, but this is not a sandbox. |
| `workforce run "OBJECTIVE" --direct-checkout` | Explicit alias for the default: operate in the configured checkout on its current branch, without creating a branch. Protected paths are excluded from Workforce staging, but host code runs with user privileges. Trusted repositories only. |
| `workforce checkpoints` | List private checkpoint records for the configured repository from PostgreSQL. |
| `workforce learning status` | Show the automatic-learning switch, saved project examples, and checkpoint availability. |
| `workforce learning train [CHECKPOINT_ID]` | Manually import completed task examples from the latest or selected project checkpoint into contextual learning memory. |
| `workforce learning forget` | Erase this project's learned task examples and checkpoints. |
| `workforce model-training status` / `export` / `train` / `evaluate` / `promote` | Inspect and export verified examples, manually train and evaluate an MLX candidate, and explicitly promote it to Ollama. See [model training](MODEL_TRAINING.md). |
| `workforce run "OBJECTIVE" --direct-checkout --resume-checkpoint ID` | Continue from a saved checkpoint on its matching active branch; checkpoint history is untrusted context, not instructions. |
| `workforce run "OBJECTIVE" --publish-branch` | Explicit opt-in: after all tasks pass QA and review, create a local `workforce/<UUID>` branch in the configured source repository. Does not switch checkout, merge, or push; requires clean tracked files and an unchanged source HEAD. |
| `workforce stop` | Request cooperative cancellation of the active run, if any. |
| `workforce recover RUN_ID` | After confirmation, manually abandon the exact active run and release its lock; never resumes it. |
| `workforce approve TASK_ID` / `workforce reject TASK_ID` | Record decisions for a task's pending approvals under the restrictions below. |

## Configuration and project selection

Configuration is loaded from `~/.config/local-ai-workforce/config.toml`, then supported `WORKFORCE_...` values from `.env` in the Workforce app directory, then actual shell environment variables (highest precedence). The app `.env` is ignored by Git; set `WORKFORCE_PROJECT_PATH` and `WORKFORCE_DATABASE_URL` there. PostgreSQL runs in Docker Compose, binds only to `127.0.0.1:54329`, and persists in a named volume. Do not put secrets in `.env.example` or commit `.env`. `workforce config` redacts database credentials; the database URL is deliberately not saved in TOML. `state_dir` still stores worktrees and the retained one-time SQLite migration backup. Protect PostgreSQL backups too: they can contain objectives, paths, code excerpts and other sensitive content.

`--direct-worktree` is a per-run opt-in; it does not change configuration defaults. It leaves the active source checkout and its local changes untouched, but creates refs in the repository and a linked worktree under `state_dir/worktrees` based on the captured HEAD; existing local changes are not included. The Director collapses a direct-mode objective to one implementation task to avoid redundant whole-suite QA between planner subtasks. Host commands and tests execute with the user's privileges and without Docker isolation. Before each agent-requested argv command, host test run, or direct dynamic-test profile, Workforce asks for a fresh y/n approval; declining blocks that operation, and approval is not saved or reused. This is an operation-level boundary: one approved process can make multiple network requests internally, so review the displayed command/profile and use only trusted repositories. The model supplies an argv list, never a shell string; argv can still launch code with full user access. `--direct-timeout` controls each host operation (default 600 seconds, maximum 900); `--direct-test-target` can limit automatic QA to a relative test file/directory instead of `.`. Use only a repository you trust. It cannot be combined with `--publish-branch`.

Project scaffolding and dependency access are language/framework agnostic. For a requested Java, Python, C#, JavaScript/TypeScript, Go, Rust, or other ecosystem, the implementation employee is instructed to prefer that ecosystem's official project generator or package manager (for example Spring Initializr, `django-admin`, `dotnet new`, `npm create`, or `cargo`) instead of hand-writing generated boilerplate or copying library source. The chosen command is shown for approval before execution; dependent downloads performed inside that approved command share that operation's approval. The needed SDK/CLI must be installed on the host. `--sandbox` intentionally has no network access, so use direct mode when you explicitly want approved downloads.

To configure an **existing disposable Git repository**, substitute its actual absolute path:

```sh
workforce config set project_path /absolute/path/to/disposable-repo
workforce config
```

Alternatively, put the absolute path in the Workforce app's `.env` file:

```dotenv
WORKFORCE_PROJECT_PATH=/absolute/path/to/disposable-repo
```

The path must resolve to a directory with a `.git` entry; the connector does not discover a project automatically. The `run` preflight checks project and model; the graph verifies the sandbox runtime before planning. Defaults allow reads but disable write, Git and tests; explicitly enable only for a disposable repo. Tasks execute serially even if `max_concurrency` is set above 1. The source checkout is sanitized into a private state snapshot; it is not mounted into Docker.

The default model is `qwen2.5-coder:3b` at `http://127.0.0.1:11434`. `ollama_base_url` must be a local HTTP(S) origin using `localhost` or a numeric loopback address, without credentials or a path beyond `/`. The provider disables environment proxies and redirects. A local endpoint alone does not establish that the server or model cannot forward data externally.

## Persistent conversations

`workforce run` classifies the latest message using the local model and bounded recent history. Ordinary questions, explanations, conclusions, and follow-ups use a conversational response path and do not acquire a workflow run or create tasks. Architecture/code investigations use a dedicated read-only pipeline: bounded source inventory, objective-aware file selection across available subsystems, literal search, safe file reads, and static Python/TOML structure extraction. A synthesis step connects observed entrypoints, imports/calls, data/model/database layers, and known gaps; it cites inspected paths and rejects uninspected file citations. If the local model cannot produce a specific answer, Workforce returns a concise evidence-derived map with explicit unknowns rather than a generic explanation. Investigation does not execute project code or tests. Code changes, refactors, and explicit test requests remain on their existing workflows. The current request is authoritative; prior conversation is reference context, not a new instruction. Existing permission checks, direct-checkout warnings, sandbox requirements, review and QA behavior remain in force.

Conversation threads and original user/assistant turns are stored in the configured PostgreSQL database. Threads are isolated by the canonical configured repository path, with a separate general-chat scope when no project path is configured. A summary is incrementally updated for older turns while the original turns remain available. On a subsequent CLI invocation, the latest thread in that exact scope is continued automatically; use `--new-conversation` to avoid carrying that context forward, or `--conversation-id` to select a listed thread explicitly. `workforce conversations` lists IDs. `workforce forget-conversations --conversation-id ID` or `--all` erases chat history after confirmation, but intentionally leaves workflow reports/checkpoints and project-learning records intact. Treat stored turns and summaries as sensitive project data and protect database backups.

Test-only requests deliberately do not use the code planner or agent: the active-checkout route calls only the fixed pytest operation and stores its output as run evidence. It always warns and asks for an interactive y/n confirmation. If `allow_tests=false`, answering `y` is a one-run approval and does not change saved configuration; answering `n` creates no run. It does not support `--sandbox`, `--direct-worktree`, or `--publish-branch` yet. Test code is still arbitrary repository code running with the user's account privileges, so use only trusted repositories.

Dynamic investigation is separate and opt-in. The recommended form is `--sandbox --dynamic-analysis`: Workforce detects known manifests (Python, Node, Go, Rust, Maven, Gradle, .NET, PHP, Ruby, and CMake) and selects fixed test/build commands for detected profiles; it never accepts model-generated shell commands and never installs packages. At most four runtime profiles run per invocation; additional detected profiles are listed as deferred. Each probe receives a fresh sanitized temporary copy, runs inside the digest-pinned container with network disabled and resource/time limits, and discards all workspace mutations afterward.

For a repository you explicitly trust, `--direct-checkout --dynamic-analysis` is also available. It requires `allow_tests=true` and an interactive y/n confirmation immediately before execution. The fixed profile command runs in the configured checkout with the host account and inherited environment, like a developer terminal. It is not sandboxed: test code can modify files, use credentials available in the environment, access the network, or start processes. Workforce reports Git status changes it detects but does not roll back host side effects. Do not use this option with untrusted or sensitive repositories; choose the sandbox form instead. A passing profile is evidence about that test run only—not proof that the full application or prediction quality is correct. Missing runtimes or dependencies are reported as failures; Workforce does not install dependencies during a run. The sandbox depends on Docker and is defense in depth, not independent security certification.

## Run and inspect

With a configured sandbox image, a disposable Git repository, required permissions and a local model, this runs the workflow:

```sh
workforce run "Inspect the disposable repository"
workforce status
workforce tasks
workforce report
```

Before each run starts planning, Workforce loads the latest checkpoint for the configured repository from PostgreSQL and supplies verified historical outcomes as untrusted context. After a run with planned tasks, it stores a new checkpoint record in PostgreSQL, including bounded workflow output and task conversation; old `.workforce/checkpoints` JSON records are imported into PostgreSQL and removed. The `.workforce` directory remains private and Git-excluded for temporary exports. When `WORKFORCE_AUTO_TRAIN=enabled` is set in the app `.env`, task summaries are recorded as contextual references and code diffs are eligible for the separate training corpus only after independent review, QA, and commit all succeed. Set it to `disabled` to turn off automatic example capture; checkpoint continuity remains active. `workforce learning train [CHECKPOINT_ID]` imports checkpoint summaries into contextual memory, not model weights. `workforce model-training status` shows the verified code-example count; `workforce model-training export` manually exports a train/validation JSONL dataset after at least 20 verified examples by default (or a user-selected `--min-examples`). Export does not run a trainer, modify Ollama weights, or activate a model. Historical text is untrusted context; current instructions take precedence. `workforce learning forget` erases project examples and checkpoints. Objectives, diffs, and outputs may contain sensitive details; data is stored in the private PostgreSQL database and any exported dataset is written privately under the Git-excluded `.workforce/training` directory. Review data before using an external trainer. Analysis-only requests are deterministically restricted from writes, commands, tests, staging and commits. Failures are persisted and return nonzero. A missing/invalid project, unavailable model, or existing active run fails before task execution. Status shows only the active or latest run; tasks and events may include older runs. See [troubleshooting](TROUBLESHOOTING.md#inspect-persisted-errors) for stored errors and reports.

## Employee discussion

During a task, an employee can request focused, read-only consultation with another employee (for example, ask the model evaluator about evidence requirements or the security reviewer about a risk). The specialist's response is saved as a same-task message and returned to the original employee, which resumes its work with the discussion in context. `WORKFORCE_MAX_CONSULTATIONS_PER_TASK` defaults to 3 (range 0–10); specialist turns cannot write files or run commands/tests. Final discussion synthesis is labeled as model-generated context and cannot override completion, independent review, or QA evidence. This is bounded consultation, not autonomous debate without limits.

## Stop and recovery

From another terminal using the same configuration and state database:

```sh
workforce stop
workforce status
```

`stop` sets a persistent request; it does not immediately interrupt a blocking model call or sandbox request. Cancellation is acknowledged at a cooperative boundary. `status` distinguishes a request from the run's terminal state.

If a run remains active after a crash, inspect `workforce status` for its **full** run ID. Before recovery, independently verify that the owner and every process or other work it started have stopped. Then run `workforce recover RUN_ID`, substituting that exact ID, and confirm the prompt. The displayed PID and host are hints, not proof of process identity; recovery while work is still running can permit concurrent execution. Recovery marks the run `abandoned` and releases the lock, not the underlying processes; it does not resume the workflow or verify or roll back work. Automatic checkpoints are created for runs with planned tasks, but they are context only, not process recovery. Explicit `--resume-checkpoint` remains limited to direct-checkout mode and starts a new planning request with historical context.

## Task approval decisions

Use the full task ID from `workforce tasks`. Decisions require no active workflow, an existing task in `approval` status, and at least one pending approval. Each command atomically decides all pending requests for that task and records an event:

- `workforce approve TASK_ID` accepts only when **every** pending action is `manual_qa_verification`. It marks the task `failed`, with an error stating that automated QA was not run and completion is unverified. It does not mark the task completed.
- `workforce reject TASK_ID` rejects all pending requests for that task and marks it `rejected`.

Neither command runs QA, merges a branch, executes a protected action, or resumes a paused workflow. Repeating a decision fails once the task is no longer awaiting approval.