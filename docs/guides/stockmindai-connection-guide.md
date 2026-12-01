# StockMindAI connection guide — deferred

## STOP: target access remains deferred

**Do not configure the connector for, connect to, inspect, read, run against, or modify StockMindAI now.** Do not search for or guess its location. No target access is authorized by this guide. StockMindAI's path is intentionally unspecified and has not been determined for this guide. The Docker executor has passed a limited disposable live test; this is not independent security review or target authorization.

Connection, inspection, and execution are prohibited until **all** of the following have occurred, in order:

1. The integrated sandbox implementation is **independently reviewed and verified**, including adversarial filesystem, network, process, image and Git metadata tests, hooks/filters, and repository-executed code.
2. The remaining security, approval policy, reliability, and end-to-end acceptance criteria have **passed**, with recorded evidence; one disposable task is insufficient.
3. An authorized human has given **explicit permission** for the specific target, path, operations, scope, and time window. Obtain that path from the authorizing human only after the preceding gates pass; do not discover it yourself.

If any condition is missing, unverified, or revoked, stop. Do not bypass, mock, or remove the execution gate to proceed. No target changes are authorized by this guide; any future changes require separate explicit human approval for their exact scope.

## Current security and approval status

- Autonomous runs require a locally built digest-pinned `sandbox_image`, explicit project path, and explicit capability permissions. The tested implementation uses a sanitized private snapshot and a Docker task container, but it has not received independent security certification. A Git worktree/snapshot alone is **not** a sandbox.
- **Production protected-operation approvals are not yet enforced.** The current `workforce approve` and `workforce reject` commands record decisions for existing tasks; approval only accepts manual QA verification, leaves automated completion unverified, and does not merge or resume a workflow. They do not authorize a connection or provide a general pre-action production approval gate.
- Do not treat disabled write, Git, or test flags, a local model, or a worktree as sufficient isolation. Repository code, Git hooks and filters may execute arbitrary code; model/server data handling and stored task records also require independent protection.
- See [security boundaries](../reference/security.md) and the [Phase 1 core report](../reports/phase-1-core-report.md) for outstanding work. Neither document establishes acceptance or authorization.

## Configuration reference for later

These are instructions for a future operator, **not permission to act on StockMindAI**. All concrete paths and commands below refer only to a hypothetical disposable test repository, not StockMindAI. Do not run any repository inspection or workflow against StockMindAI before all three gates above pass.

1. Work from the Workforce environment with the installed `workforce` CLI. Configuration is stored at `~/.config/local-ai-workforce/config.toml`; PostgreSQL state runs in the local Docker Compose volume and task worktrees remain under the local state directory. Protect the `.env`, Docker volume, and backups: they can contain repository paths, objectives and code excerpts.
2. Obtain the absolute path to a **disposable Git repository** created for testing. The connector requires an existing directory with a `.git` entry; it does not discover repositories implicitly. The following path is a disposable example only and is not the StockMindAI path:

   ```sh
   workforce config set sandbox_image sha256:LOCAL_IMAGE_ID
   workforce config set project_path /tmp/workforce-disposable-example
   ```

   This saves local configuration; it does not by itself create or validate the example repository, or override the isolation gate. `WORKFORCE_PROJECT_PATH`, if present in the environment, overrides the saved `project_path` when configuration is loaded. Clear or deliberately set that environment variable before configuring, then check the effective configuration with `workforce config`. Configuration saves the full effective configuration, so review other environment overrides as well.
3. Keep capabilities disabled unless specifically required and separately authorized for a disposable test. To explicitly select the restrictive settings:

   ```sh
   workforce config set allow_read false
   workforce config set allow_write false
   workforce config set allow_git false
   workforce config set allow_tests false
   workforce config
   ```

   Reads default to enabled; writes, Git, and tests default to disabled. These flags are permissions, not a sandbox or approval system. Enabling them cannot bypass the current execution gate.
4. Only after independent sandbox verification, acceptance, and explicit human authorization, use the authorized path supplied by that human as the `project_path` value via the same `workforce config set project_path` syntax. Recheck the effective configuration and authorized scope before any connection or inspection. Reassess the then-current implementation and instructions: this guide describes the present prototype, not a guarantee of future behavior.
5. Do not execute a workflow or make, stage, commit, merge, or otherwise apply target changes unless the human has separately authorized those precise actions and the applicable enforced controls and acceptance criteria are in place. Stop on any uncertainty or failed check.