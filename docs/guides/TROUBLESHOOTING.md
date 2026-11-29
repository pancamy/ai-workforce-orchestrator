# Troubleshooting

Start with `workforce status`, `workforce health`, `workforce config`, `workforce tasks` and `workforce report`. `status` shows the active run or, if none exists, the latest one; task and event output can include older records. `health` reports model readiness and explicitly says repository execution is disabled. See the [CLI guide](CLI_GUIDE.md) and [security boundaries](../reference/SECURITY.md).

## Run fails with an isolation error

`Repository subprocess execution is disabled: a validated isolation backend is not available` is the expected fail-closed behavior, even when write, Git and test flags are enabled. With valid project and model preflight, the CLI prints a run ID, reports the error, exits nonzero, persists a `failed` run and releases the active lock. It stops before planning, so no tasks or worktrees are created by that run. `workforce report` normally includes a `workflow_error` event. Do not bypass or mock the gate to run against real or sensitive repositories; a worktree is not a sandbox.

If there is no new run record, look at the preceding message: project validation, model availability and the single-active-run check happen before run acquisition. A read-only warning is not the isolation error, and changing `allow_write` will not fix it.

## Ollama or model unavailable

1. Run `workforce config`, `workforce start` and `workforce health`. `start` and `health` exit nonzero if the service cannot be reached or the configured model is not listed.
2. Ensure the local Ollama service is running, then inspect locally installed model names with `ollama list`. Pull the desired model if necessary, for example `ollama pull qwen2.5-coder:3b`, and set the exact configured name with `workforce config set ollama_model qwen2.5-coder:3b`.
3. Check `ollama_base_url` against the actual local service endpoint; the default is `http://127.0.0.1:11434`. Only a local HTTP(S) origin using `localhost` or a numeric loopback address is accepted, without credentials or a non-root path. Environment variables such as `WORKFORCE_OLLAMA_MODEL` and `WORKFORCE_OLLAMA_BASE_URL` override the file; unset or correct an unintended override before saving configuration.
4. If listing succeeds but inference fails, inspect the actual error and local Ollama logs. Readiness only lists models; it does not test inference. Check memory and choose a smaller model or adjust limits carefully. The client timeout defaults to 180 seconds; model input/output byte limits and per-run call/requested-token budgets can also reject requests. Model JSON must be a JSON object; malformed or empty responses fail rather than proving success.

The opt-in live tests use synthetic fixtures and a hard-coded local endpoint and model (`127.0.0.1:11434`, `qwen2.5-coder:3b`), not necessarily the CLI configuration. Their failures should be diagnosed from their actual output; successful synthetic inference does not establish autonomous execution or sandbox safety. The acceptance test expects the gate to block execution.

## Project, configuration or installation errors

- If `workforce` is not found, activate the project's virtual environment and install from the Workforce repository root as shown in the [CLI guide](CLI_GUIDE.md#install-and-check-readiness). Python 3.11+ and Git are required; Ollama is installed separately.
- If `workforce` exists but its launcher references a Python executable under an old project path, the virtual environment may have been moved. Create a fresh environment at the current location, activate it, and reinstall the package; do not assume an existing `.venv` is portable. For example, from the repository root, use `python3 -m venv .venv-fresh`, `source .venv-fresh/bin/activate`, then `python -m pip install -e '.[dev]'`. Preserve anything needed from the old environment before removing it.
- `Set project_path ... first`, an inaccessible path, or `Configured project_path must be a Git repository` means preflight failed before a run was acquired. Set an existing disposable repository's absolute path, and check its `.git` entry. Do not point it at a production or sensitive repository.
- An unknown field, out-of-range value, invalid URL or inconsistent token settings can cause configuration validation to fail. `ollama_output_tokens` must be smaller than `ollama_context_tokens`. Check the effective environment overrides and config file; invalid existing configuration may prevent even `workforce config` from loading. `config set` validates before saving and saves all effective settings, including environment overrides.
- Database or config permission errors require checking the user's access to the configured state directory and config directory. Do not delete the database to clear an active lock; that loses history and is not safe process recovery.

## Active run, cancellation or stale lock

Only one run may be active in a state database. If another invocation reports an active run, get its full ID and state from `workforce status`. `workforce stop` requests cancellation; it does not forcibly interrupt a blocking model call or subprocess. Wait for acknowledgment and verify the resulting status. A request that arrives too late may leave the run `completed`, not `cancelled`.

After a crash, an active lock is not automatically released just because a process exited. Independently verify that the owner and all work it started have stopped. Only then run `workforce recover RUN_ID` with the exact ID and confirm. The command displays recorded PID and host, but these do not prove identity; abandoning a live run risks concurrent execution. Recovery marks the run `abandoned` and releases the lock; it does not stop processes, resume work, roll back changes, or verify results. Check `workforce status` afterward.

## Approval rejected or task remains failed

`approve` and `reject` need a full task ID, a task in `approval` status, pending requests, and no active run. `approve` accepts only if all pending requests are `manual_qa_verification`; mixed or other actions are refused without a decision. A successful manual acceptance deliberately leaves the task `failed` because automated QA and completion remain unverified. `reject` marks the task `rejected`. Neither action merges, runs tests or resumes the workflow. The current production gate prevents new tasks from reaching this stage.

## Inspect persisted errors

The CLI has no run-detail or task-detail command. `workforce status` omits stored error text, `workforce tasks` omits task errors, and `workforce report` shows at most 50 events with details truncated to 160 characters and task IDs shortened. For full diagnostics, use a **read-only** SQLite query against the configured database. The example uses the default state directory; replace the path if `workforce config` shows a different `state_dir`:

```sh
DB="$HOME/.local/state/local-ai-workforce/workforce.sqlite3"
sqlite3 -readonly "$DB" "SELECT id, status, cancellation_requested, started_at, finished_at, error, report FROM workflow_runs ORDER BY rowid DESC LIMIT 10;"
sqlite3 -readonly "$DB" "SELECT id, status, title, error, result FROM tasks ORDER BY created_at DESC LIMIT 20;"
sqlite3 -readonly "$DB" "SELECT id, created_at, task_id, kind, details FROM events ORDER BY id DESC LIMIT 50;"
sqlite3 -readonly "$DB" "SELECT task_id, action, decision, details FROM approvals ORDER BY created_at DESC LIMIT 20;"
```

The `workflow_runs` row stores a run error and, when produced, the full run report; a caught workflow exception also produces a `workflow_error` event. Task failures have their own error fields and events, and approval decisions also produce events. Failures before acquisition have no new run row; a run with non-completed graph results can have a generic run error plus more specific task errors or a stored report. Cancellation requests are not equivalent to cancellation. Records may contain sensitive objectives, paths and code, so restrict access and sanitize diagnostic output before sharing. Do not edit SQLite records to simulate approval, cancellation or recovery.