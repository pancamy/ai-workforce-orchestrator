# Installation and local model setup

1. Install Python 3.11+, Git, and Docker Desktop. Python 3.12.16, Git, and Docker Desktop are available in the tested development environment.
2. Install Ollama for macOS, launch it, and pull a local model. With 8 GiB unified memory, prefer a small quantized model (for example `qwen2.5-coder:3b`) and use `workforce config set ollama_model qwen2.5-coder:3b`.
3. Create and activate a virtual environment, then install this project with `python -m pip install -e '.[dev]'`.
4. Build the runtime image following [the sandbox guide](SANDBOX_EKSPERIMENTAL.md). The runtime is pinned to a local immutable image ID and never pulls images.
5. Configure `workforce config set sandbox_image sha256:IMAGE_ID` using the output of `docker image inspect ... --format '{{.Id}}'`; `workforce start` and `health` verify the local runtime, Git, pytest and Ollama.
6. Create a disposable Git repository and explicitly set its absolute path. Do not configure StockMindAI or a production/sensitive repository.
7. Review [security boundaries](../reference/SECURITY.md), then enable `allow_write=true`, `allow_git=true`, and `allow_tests=true` only for the disposable test. These permissions do not provide a general shell.
8. No cloud inference fallback is configured. Do not use real targets until independent security review and the remaining acceptance items pass.

State and database are stored under `~/.local/state/local-ai-workforce`; configuration is in `~/.config/local-ai-workforce/config.toml`.
