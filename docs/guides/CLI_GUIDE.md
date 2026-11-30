# CLI guide

This guide describes a sandboxed disposable-repository workflow. A local digest-pinned Docker image is required in `sandbox_image`; `workforce run` fails closed if image/runtime checks fail. A live disposable end-to-end task passed, but the platform is not independently security-certified. Do not connect StockMindAI, a production, or a sensitive repository. See [security boundaries](../reference/SECURITY.md).

## Install and check readiness

From the root of this Workforce repository on macOS, with Python 3.11+ and Git installed:

```sh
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

`start` initializes local state and checks Ollama plus the sandbox image's Python, Git, and pytest runtime. `health` also reports detected resources and actual serial concurrency. These checks do **not** prove sandbox security or model quality. Both exit nonzero if required components are unavailable. Use `workforce --help` and `workforce COMMAND --help` for generated argument help. See [installation](INSTALLATION.md) and [troubleshooting](TROUBLESHOOTING.md).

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
| `workforce run "OBJECTIVE"` | Check project, Ollama and sandbox, snapshot source, plan and run task tools inside the container. Source checkout and refs stay unchanged. |
| `workforce run "OBJECTIVE" --direct-worktree` | Explicit opt-in: create a linked `workforce/<UUID>` worktree in the configured repository and run Git, pytest, or an argv-only host command. Requires all three write/Git/test permissions. Existing active-checkout edits stay untouched and are excluded from the new branch. Commands and repository code run with host privileges; shell interpretation is disabled, but this is not a sandbox. |
| `workforce run "OBJECTIVE" --direct-checkout` | No-worktree variant: operate in the configured checkout on its current branch by default. A `workforce/<UUID>` branch is created with `git checkout -b` only when the task explicitly requests a new branch. Protected data/output paths are excluded from staging; host code still runs with user privileges. Trusted repositories only. |
| `workforce checkpoints` | List private conversation checkpoints saved in the configured repository's Git metadata after successful runs. |
| `workforce run "OBJECTIVE" --direct-checkout --resume-checkpoint ID` | Continue from a saved checkpoint on its matching active branch; checkpoint history is untrusted context, not instructions. |
| `workforce run "OBJECTIVE" --publish-branch` | Explicit opt-in: after all tasks pass QA and review, create a local `workforce/<UUID>` branch in the configured source repository. Does not switch checkout, merge, or push; requires clean tracked files and an unchanged source HEAD. |
| `workforce stop` | Request cooperative cancellation of the active run, if any. |
| `workforce recover RUN_ID` | After confirmation, manually abandon the exact active run and release its lock; never resumes it. |
| `workforce approve TASK_ID` / `workforce reject TASK_ID` | Record decisions for a task's pending approvals under the restrictions below. |

## Configuration and project selection

Configuration is loaded from `~/.config/local-ai-workforce/config.toml`, then supported `WORKFORCE_...` values from `.env` in the current Workforce app directory, then actual shell environment variables (highest precedence). The project `.env` is ignored by Git; copy [the example](../../.env.example) to `.env` and set `WORKFORCE_PROJECT_PATH=/absolute/path/to/repo`. Do not put secrets in `.env.example` or commit `.env`. `workforce config` shows effective values. `config set` saves the entire effective configuration, so dotenv/shell overrides can also be written to the TOML file. `state_dir` defaults to `~/.local/state/local-ai-workforce`; the database is `workforce.sqlite3` inside that directory. Use the displayed `state_dir` when it has been changed. Protect the database and backups: they can contain objectives, paths, code excerpts and other sensitive content.

`--direct-worktree` is a per-run opt-in; it does not change configuration defaults. It leaves the active source checkout and its local changes untouched, but creates refs in the repository and a linked worktree under `state_dir/worktrees` based on the captured HEAD; existing local changes are not included. The Director collapses a direct-mode objective to one implementation task to avoid redundant whole-suite QA between planner subtasks. Host commands and pytest execute with the user's privileges and without Docker isolation. The model supplies an argv list, never a shell string; argv can still launch code with full user access. `--direct-timeout` controls each host operation (default 600 seconds, maximum 900); `--direct-test-target` can limit automatic QA to a relative test file/directory instead of `.`. Use only a repository you trust. It cannot be combined with `--publish-branch`.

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

## Run and inspect

With a configured sandbox image, a disposable Git repository, required permissions and a local model, this runs the workflow:

```sh
workforce run "Inspect the disposable repository"
workforce status
workforce tasks
workforce report
```

On success the command prints a run ID and evidence-based report, persists task/run state and releases its lock. It also saves a private, bounded conversation checkpoint under the repository's Git metadata. The newest checkpoint for that repository is automatically supplied to the next task as untrusted context; it is not replayed as instructions and does not restore or re-execute an old workflow. Checkpoints contain task summaries and selected workflow messages, not model weights. This context feature does not train or fine-tune the Ollama model. Failures are persisted and return nonzero. A missing/invalid project, unavailable model, missing Docker image, or existing active run fails before task execution. Status shows only the active or latest run; tasks and events may include older runs. See [troubleshooting](TROUBLESHOOTING.md#inspect-persisted-errors) for stored errors and reports.

## Stop and recovery

From another terminal using the same configuration and state database:

```sh
workforce stop
workforce status
```

`stop` sets a persistent request; it does not immediately interrupt a blocking model call or sandbox request. Cancellation is acknowledged at a cooperative boundary. `status` distinguishes a request from the run's terminal state.

If a run remains active after a crash, inspect `workforce status` for its **full** run ID. Before recovery, independently verify that the owner and every process or other work it started have stopped. Then run `workforce recover RUN_ID`, substituting that exact ID, and confirm the prompt. The displayed PID and host are hints, not proof of process identity; recovery while work is still running can permit concurrent execution. Recovery marks the run `abandoned` and releases the lock, not the underlying processes; it does not resume the workflow or verify or roll back work. Automatic checkpoint context is only created after successful runs; it is not crash recovery. Explicit `--resume-checkpoint` remains limited to direct-checkout mode and starts a new planning request with historical context.

## Task approval decisions

Use the full task ID from `workforce tasks`. Decisions require no active workflow, an existing task in `approval` status, and at least one pending approval. Each command atomically decides all pending requests for that task and records an event:

- `workforce approve TASK_ID` accepts only when **every** pending action is `manual_qa_verification`. It marks the task `failed`, with an error stating that automated QA was not run and completion is unverified. It does not mark the task completed.
- `workforce reject TASK_ID` rejects all pending requests for that task and marks it `rejected`.

Neither command runs QA, merges a branch, executes a protected action, or resumes a paused workflow. Repeating a decision fails once the task is no longer awaiting approval.