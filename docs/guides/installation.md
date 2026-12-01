# Installation and local model setup

1. Install Python 3.11+, Git, and Docker Desktop. Python 3.12.16, Git, and Docker Desktop are available in the tested development environment.
2. Copy `.env.example` to `.env`, keep its local database credentials private, then start PostgreSQL: `docker compose up -d postgres`. It binds to loopback port 54329 and stores data in a named Docker volume.
3. Install Ollama for macOS, launch it, and pull a local model. With 8 GiB unified memory, prefer a small quantized model (for example `qwen2.5-coder:3b`) and use `workforce config set ollama_model qwen2.5-coder:3b`.
4. Create and activate a virtual environment, then install this project with `python -m pip install -e '.[dev]'`.
5. Docker sandbox is optional. If you want it, build the runtime image following [the sandbox guide](sandbox-eksperimental.md) and configure its immutable ID using `workforce config set sandbox_image sha256:IMAGE_ID`.
6. `workforce health` checks PostgreSQL/Ollama, and checks sandbox readiness only when an image is configured. `workforce run` defaults to the active checkout and host execution; add `--sandbox` to opt into the isolated Docker snapshot.
7. Create a disposable Git repository and explicitly set its absolute path. Do not configure StockMindAI or a production/sensitive repository.
8. Review [security boundaries](../reference/security.md); only enable `allow_write=true`, `allow_git=true`, and `allow_tests=true` for a disposable trusted repository. These permissions do not provide a general shell.
9. No cloud inference fallback is configured. Do not use real targets until independent security review and the remaining acceptance items pass.

The PostgreSQL data volume is managed by Docker Compose. Existing SQLite state under `~/.local/state/local-ai-workforce/workforce.sqlite3` is imported once at first connection and retained unchanged as a rollback backup. Configuration is in `~/.config/local-ai-workforce/config.toml`; connection credentials should stay in the ignored `.env` file rather than that config file.
