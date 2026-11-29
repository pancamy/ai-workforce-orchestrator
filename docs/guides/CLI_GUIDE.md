# CLI guide

This guide describes the current `workforce` command, not a fully operational autonomous workforce. **Repository execution is disabled:** after the project and model checks pass, `workforce run` normally records a failed run at the unconditional isolation gate, before planning or executing repository code. Git worktrees are not a sandbox, and configuration flags do not bypass the gate. Do not connect a production or sensitive repository. See [security boundaries](../reference/SECURITY.md).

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

`start` initializes the state database and checks that Ollama can list the configured model; `health` also shows detected memory, CPUs, configured concurrency, actual concurrency and the disabled execution gate. These checks do **not** prove inference, model quality, or end-to-end execution. Both exit nonzero if the model is unavailable. Use `workforce --help` and `workforce COMMAND --help` for generated argument help. See [installation](INSTALLATION.md) and [troubleshooting](TROUBLESHOOTING.md).

## Commands

| Command | Current behavior |
| --- | --- |
| `workforce start` | Initialize local state and check Ollama/model availability. |
| `workforce status` | Show model and configured project, the active run or otherwise the latest run, cancellation request, pending-task count and pending-approval count. |
| `workforce health` | Show model, database location, detected resources, concurrency and execution-gate status. |
| `workforce employees` | List employee identities, roles and allowed tools. |
| `workforce tasks` | List persisted task IDs, statuses, roles and titles across runs. |
| `workforce report` | Show up to the 50 most recent events, oldest first within that window; task IDs and details are truncated in the display. This is not the stored workflow run report. |
| `workforce config` or `workforce config show` | Show the effective configuration. |
| `workforce config set KEY VALUE` | Validate a field and save the effective configuration to the user's config file. |
| `workforce run "OBJECTIVE"` | Check the project and model, acquire the single-run lock, then normally fail at the isolation gate. |
| `workforce stop` | Request cooperative cancellation of the active run, if any. |
| `workforce recover RUN_ID` | After confirmation, manually abandon the exact active run and release its lock; never resumes it. |
| `workforce approve TASK_ID` / `workforce reject TASK_ID` | Record decisions for a task's pending approvals under the restrictions below. |

## Configuration and project selection

Configuration is loaded from `~/.config/local-ai-workforce/config.toml` if present, with supported `WORKFORCE_...` environment variables overriding corresponding file values. `workforce config` shows the effective values, including overrides. `config set` saves the entire effective configuration, so environment overrides can also be written to the file. `state_dir` defaults to `~/.local/state/local-ai-workforce`; the database is `workforce.sqlite3` inside that directory. Use the displayed `state_dir` when it has been changed. Protect the database and backups: they can contain objectives, paths, code excerpts and other sensitive content.

To configure an **existing disposable Git repository**, substitute its actual absolute path:

```sh
workforce config set project_path /absolute/path/to/disposable-repo
workforce config
```

The path must resolve to a directory with a `.git` entry; the connector does not discover a project automatically. The `run` preflight checks the project and local model before it creates a run. Defaults allow reads but disable write, Git and tests. Setting `allow_write`, `allow_git` or `allow_tests` to `true` does not enable execution: the safety gate remains unconditional. Tasks execute serially in the implemented graph even if `max_concurrency` is set above 1.

The default model is `qwen2.5-coder:3b` at `http://127.0.0.1:11434`. `ollama_base_url` must be a local HTTP(S) origin using `localhost` or a numeric loopback address, without credentials or a path beyond `/`. The provider disables environment proxies and redirects. A local endpoint alone does not establish that the server or model cannot forward data externally.

## Run and inspect

With a configured disposable repository and an available model, this illustrates the **expected failure**, not a working repair:

```sh
workforce run "Inspect the disposable repository"
workforce status
workforce tasks
workforce report
```

The normal production path prints a run ID and an isolation error, exits nonzero, stores the run as `failed` with an error and finish time, and releases its active lock. It does not create planned tasks or worktrees. A missing/invalid project, unavailable model, or existing active run prevents acquisition, so that invocation does not create a new failed run. Status shows only the active or latest run; tasks and events may include older runs. See [troubleshooting](TROUBLESHOOTING.md#inspect-persisted-errors) for full stored errors and reports.

## Stop and recovery

From another terminal using the same configuration and state database:

```sh
workforce stop
workforce status
```

`stop` sets a persistent request; it does not kill a process or interrupt a blocking model call or subprocess. Cancellation must be acknowledged at a cooperative boundary, and a late request can coexist with a completed run. `status` distinguishes the request from the run's actual state. The current gate normally fails too quickly for this to be useful.

If a run remains active after a crash, inspect `workforce status` for its **full** run ID. Before recovery, independently verify that the owner and every process or other work it started have stopped. Then run `workforce recover RUN_ID`, substituting that exact ID, and confirm the prompt. The displayed PID and host are hints, not proof of process identity; recovery while work is still running can permit concurrent execution. Recovery marks the run `abandoned` and releases the lock, not the underlying processes; it does not resume the workflow or verify or roll back work. There is no automatic stale-lock recovery or checkpoint resume.

## Task approval decisions

Use the full task ID from `workforce tasks`. Decisions require no active workflow, an existing task in `approval` status, and at least one pending approval. Each command atomically decides all pending requests for that task and records an event:

- `workforce approve TASK_ID` accepts only when **every** pending action is `manual_qa_verification`. It marks the task `failed`, with an error stating that automated QA was not run and completion is unverified. It does not mark the task completed.
- `workforce reject TASK_ID` rejects all pending requests for that task and marks it `rejected`.

Neither command runs QA, merges a branch, executes a blocked action, or resumes a paused workflow. Repeating a decision fails once the task is no longer awaiting approval. These commands can operate on persisted records, but the currently gated production run does not reach task creation or an approval stage.