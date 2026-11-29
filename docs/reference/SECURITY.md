# Permissions and security boundaries

- Repository reads are enabled by default and can be disabled. Write, Git, and test capabilities are disabled by default; enable each explicitly in local configuration.
- **Fail-closed gate:** agent Git operations, worktree creation, pytest execution, and the autonomous graph are disabled unconditionally until a validated isolation backend is implemented. Configuration cannot turn the gate off. The test suite mocks it only for selected trusted disposable-repository tests.
- The intended task worktrees and `workforce/*` branches are not an OS isolation boundary. Agent changes are never automatically merged.
- Direct file operations use descriptor-relative traversal with no-follow flags, reject symlinks, hard-linked files, sensitive paths and non-regular files, and fail closed on unsupported platforms. They are not a sandbox: external directory renames, mounts, hard-link races and sensitive-name aliases remain concerns. Writes are not atomic.
- Agents cannot request arbitrary shell commands, but command allowlists and timeout limits are not isolation. The intended pytest and Git operations are currently blocked.
- Sensitive filenames are blocked by the direct write tool, and destructive operations, training, deployment, external transmission, and branch merges are not exposed as direct agent tools. **This is not enforcement against executed code.**
- Without a proper sandbox, pytest executes arbitrary repository and agent-written Python with the user's privileges, and Git hooks and filters can execute code. They can delete files, transmit data, or bypass approvals. Do not remove the gate until filesystem, network, process and Git metadata isolation are validated with adversarial tests and independent review.
- Ollama is constrained to loopback with proxies and redirects disabled, but this does not prove that the configured server or model itself cannot forward data externally. Use a known local model, and enforce outbound restrictions independently.
- Treat model output as untrusted input. Tool names/arguments are validated, role tools are allowlisted, plan size/dependencies are bounded, retries are capped, and JSON errors fail closed.
- Agent conversations and tool evidence are task-linked in local SQLite. The database contains repository paths and potentially code excerpts; secure the local account and database backups.
- The current `approve`/`reject` commands record a decision on a known task; they do not merge branches, execute blocked operations, or resume a paused model turn.
- This is a prototype, not a hardened security boundary. Do not point it at StockMindAI, production, or sensitive repositories until isolation, policy enforcement, and independent security testing are completed.
