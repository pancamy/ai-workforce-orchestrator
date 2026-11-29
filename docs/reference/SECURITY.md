# Permissions and security boundaries

- Repository reads are enabled by default and can be disabled. Write, Git, and test capabilities are disabled by default; enable each explicitly in local configuration.
- Project paths must point to a Git worktree/repository and each task uses its own `workforce/*` branch/worktree. The primary checkout is not the agent's write root. Agent changes are never merged automatically.
- Direct tool path checks reject ordinary traversal/symlink escapes, but are not race-free under concurrent filesystem changes. Reads and writes have a configurable byte limit.
- Agents cannot run arbitrary shell commands. The executor permits only a fixed pytest invocation and bounded Git status/diff/commit operations. Timeouts and output limits apply.
- Sensitive filenames are blocked by the direct write tool, and destructive operations, training, deployment, external transmission, and branch merges are not exposed as direct agent tools. **This is not enforcement against executed code.**
- Pytest executes arbitrary repository and agent-written Python with the user's privileges, including network and filesystem access; Git hooks and filters may also execute code. A worktree is not an OS sandbox. A test or hook can delete files, transmit data, train a model, modify production databases, or bypass approvals. Command timeouts and allowlists do not prevent this. Do not enable execution against untrusted or real projects; a hardened isolation boundary is required before autonomous deployment.
- Ollama is constrained to loopback with proxies and redirects disabled, but this does not prove that the configured server or model itself cannot forward data externally. Use a known local model, and enforce outbound restrictions independently.
- Treat model output as untrusted input. Tool names/arguments are validated, role tools are allowlisted, plan size/dependencies are bounded, retries are capped, and JSON errors fail closed.
- Agent conversations and tool evidence are task-linked in local SQLite. The database contains repository paths and potentially code excerpts; secure the local account and database backups.
- The current `approve`/`reject` commands record a decision on a known task; they do not merge branches, execute blocked operations, or resume a paused model turn.
- This is a prototype, not a hardened security boundary. Do not point it at StockMindAI, production, or sensitive repositories until isolation, policy enforcement, and independent security testing are completed.
