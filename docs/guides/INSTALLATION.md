# Installation and local model setup

1. Install Python 3.11+ and Git. Python 3.12.16 and Git are available in the observed development environment.
2. Install Ollama for macOS, launch it, and pull a local model. With 8 GiB unified memory, prefer a small quantized model (for example `qwen2.5-coder:3b`) and use `workforce config set ollama_model qwen2.5-coder:3b`.
3. Create and activate a virtual environment, then install this project with `python -m pip install -e '.[dev]'`.
4. Run `workforce start`; it verifies local service and model availability. No cloud API fallback is configured.
5. Create a disposable Git repository for testing and explicitly configure its absolute path. Do not configure StockMindAI or a production repository at this stage.
6. After reviewing [security boundaries](../reference/SECURITY.md), enable the minimum needed capabilities, e.g. `workforce config set allow_git true`, `workforce config set allow_write true`, `workforce config set allow_tests true`.
7. Test execution is not sandboxed. Only run trusted disposable code in a suitably isolated environment; see [security boundaries](../reference/SECURITY.md). Do not use on real targets until the remaining security work is completed.

State and database are stored under `~/.local/state/local-ai-workforce`; configuration is in `~/.config/local-ai-workforce/config.toml`.
