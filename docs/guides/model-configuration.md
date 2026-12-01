# Model configuration

The CLI uses one Ollama model for the Director, employees and model-based review. The default is `qwen2.5-coder:3b` at `http://127.0.0.1:11434`. There is no MLX backend or automatic cloud-provider fallback. Repository execution additionally requires Docker Desktop and a local digest-pinned `sandbox_image` with Python, Git and pytest; model availability alone is not sufficient. See [sandbox setup](sandbox-eksperimental.md).

## Set up a trusted local model

Install and start Ollama, then pull a model you trust and have resources to run. The default is a starting point, not a quality or memory guarantee:

```sh
ollama pull qwen2.5-coder:3b
workforce config set ollama_model qwen2.5-coder:3b
workforce config set ollama_base_url http://127.0.0.1:11434
workforce config
workforce start
workforce health
```

`start` and `health` check Ollama and verify the configured container image exposes Git/pytest and runs under the sandbox restrictions; they do not prove model quality, full security, or general workflow success. A disposable live CLI run has passed. `health` reports configured concurrency and actual workflow concurrency. To select another installed Ollama model, pass its exact model name to `workforce config set ollama_model NAME` and check readiness again.

Only HTTP(S) origins using `localhost` or a numeric loopback address are accepted; paths other than `/`, credentials, query strings and fragments are rejected. `localhost` is pinned to `127.0.0.1` for the client. The client disables environment proxy use and redirects. Loopback does not establish that the server or model is trustworthy or cannot forward content externally: use a known local server and model and enforce outbound restrictions independently. Do not connect StockMindAI or any sensitive or production repository.

## Sandbox image required for `workforce run`

Build the image from [the sandbox Dockerfile](../../docker/sandbox.Dockerfile), inspect its immutable local ID, then set `workforce config set sandbox_image sha256:IMAGE_ID`. Do not use a tag such as `:latest`; the app only accepts a sha256 image ID or repository digest. The image must already exist locally, declare no Docker volumes, and provide Python 3, Git and pytest. `start`, `health`, and graph startup perform runtime checks; missing image/runtime fails closed. No auto-pull occurs.

The current acceptance image is only an example of a locally built artifact; build and inspect your own image before use. Build-time package downloads require network, but task containers use `network=none`. Configure `project_path` only for disposable repos and explicitly enable `allow_write`, `allow_git`, and `allow_tests` after review. The live sandbox is defense-in-depth, not independent security certification.

## Configuration and precedence

`workforce config` or `workforce config show` displays effective configuration. `workforce config set KEY VALUE` validates and saves the effective configuration to `~/.config/local-ai-workforce/config.toml`. Environment variables listed below override corresponding file values on load; unset an override before changing that field persistently. Because `config set` saves the full effective configuration, other active environment overrides can also be written to the file. State defaults to `~/.local/state/local-ai-workforce`.

For example, tune settings persistently:

```sh
workforce config set ollama_context_tokens 4096
workforce config set ollama_output_tokens 512
workforce config set ollama_num_threads 2
workforce config set workflow_max_model_calls 32
workforce config set workflow_max_requested_tokens 262144
workforce config set max_agent_steps 0
workforce config set max_revisions 2
workforce config
```

These are illustrative settings, not recommended guarantees. When reducing context below the current output limit, reduce output first. The output limit must always be strictly less than context. Alternatively, use an environment override for a single command, for example:

```sh
WORKFORCE_OLLAMA_CONTEXT_TOKENS=4096 WORKFORCE_OLLAMA_OUTPUT_TOKENS=512 workforce health
```

## Model limits

| Config field | Environment override | Default and validation | Meaning |
| --- | --- | --- | --- |
| `ollama_base_url` | `WORKFORCE_OLLAMA_BASE_URL` | `http://127.0.0.1:11434` | Loopback-only Ollama origin. |
| `ollama_model` | `WORKFORCE_OLLAMA_MODEL` | `qwen2.5-coder:3b` | Model name sent to Ollama. |
| `ollama_context_tokens` | `WORKFORCE_OLLAMA_CONTEXT_TOKENS` | Hardware-derived; 256–131072 | Sent as `num_ctx`. |
| `ollama_output_tokens` | `WORKFORCE_OLLAMA_OUTPUT_TOKENS` | 1024; 1–32768 and less than context | Sent as `num_predict`. |
| `ollama_max_input_bytes` | `WORKFORCE_OLLAMA_MAX_INPUT_BYTES` | 24000; 1–1000000 | Maximum combined UTF-8 bytes of system and user prompt before the chat call. |
| `ollama_max_output_bytes` | `WORKFORCE_OLLAMA_MAX_OUTPUT_BYTES` | 65536; 1–1000000 | Maximum UTF-8 bytes in returned message content, checked after the response. |
| `ollama_num_threads` | `WORKFORCE_OLLAMA_NUM_THREADS` | Unset by default; 1–256 when set | Sent as `num_thread` only when set; otherwise Ollama chooses. |

The default context uses detected physical RAM: 8192 tokens at 16 GiB or more, 4096 at 8 GiB or more, and 2048 below 8 GiB or when unknown. This is a coarse starting heuristic, not a memory cap or a measurement of currently free memory. The code can recommend up to four CPU threads, but does **not** apply that recommendation by default. Ollama also receives `temperature=0.1` and JSON format requests; malformed or non-object JSON is rejected by the callers that parse it. Byte limits are not token counts; input limits do not guarantee that a prompt fits the model's context.

## Workflow budgets and execution limits

| Config field | Environment override | Default; allowed range | Meaning |
| --- | --- | --- | --- |
| `workflow_max_model_calls` | `WORKFORCE_MAX_MODEL_CALLS` | 32; 1–10000 | Maximum reserved chat calls per run. |
| `workflow_max_requested_tokens` | `WORKFORCE_MAX_REQUESTED_TOKENS` | 262144; 1–1000000000 | Maximum summed requested capacity per run. |
| `max_agent_steps` | `WORKFORCE_MAX_AGENT_STEPS` | 0; 0–10000 | Per-attempt turn cap; 0 disables this cap. Existing saved settings and environment overrides take precedence over the new default. |
| `max_revisions` | `WORKFORCE_MAX_REVISIONS` | 2; 0–5 | Additional attempts after the initial attempt when review/QA requests revisions. |
| `max_consultations_per_task` | `WORKFORCE_MAX_CONSULTATIONS_PER_TASK` | 3; 0–10 | Maximum read-only specialist consultations for the assigned employee within each task. |
| `max_concurrency` | `WORKFORCE_MAX_CONCURRENCY` | 1; 1–4 | Configured value only; workflow tasks currently execute serially even if increased. |

The CLI creates one fresh budget shared by planning, employee execution and model review for each run. Each attempted Ollama chat reserves one call and `ollama_context_tokens + ollama_output_tokens` requested tokens before the API call. This deliberately double-counts the output allowance if it fits within context. Reservations are not refunded on transport or response errors; input rejected before reservation does not spend the budget. This is requested capacity, not actual token usage, billing, or a memory ceiling. A request exceeding either budget is refused. For example, 4096 context plus 512 output reserves 4608 per call; 32 such calls reserve 147456, subject also to the call limit.

By default the agent has no separate step cap (`max_agent_steps=0`), but the shared workflow call and requested-capacity budgets still apply across planning, employees and review. For a larger task, increase **both** workflow budgets as needed; raising the call budget alone may not suffice. Existing configuration files may still contain a positive cap; set it to `0` to disable it. Calling an agent directly with an unbudgeted model and no step cap can loop indefinitely. A model can repeatedly use tools and fail to return `done`; increasing a limit does not ensure completion. Model calls use a 180-second client timeout in normal CLI construction; there is no overall workflow deadline. Cancellation is cooperative and does not interrupt an in-progress blocking call.

Separate workspace limits include `max_file_bytes` (default 1000000; range 1024–10000000) and `command_timeout_seconds` (default 120; range 1–900). These are configurable using `workforce config set` but have no environment overrides in the current loader. They do not provide isolation or a workflow-wide timeout.

## Live-test evidence and troubleshooting

Earlier live attempts showed repeated tool calls and invalid Director dependencies. The current agent loop guard and one-shot edit-recovery path enabled a live disposable CLI run to fix a calculator defect, pass pytest and commit on a `workforce/*` branch in about 29 seconds (one observed run; not a benchmark). The source checkout remained unchanged. This does not establish reliability on other tasks or roles. See [the live tests](../../tests/test_phase2_live.py). These observations are not performance guarantees.

- **Model unavailable:** check that Ollama is running, the endpoint is a permitted loopback origin, and the configured model is pulled; use `workforce start` or `workforce health` for details.
- **Invalid context/output configuration:** ensure output is smaller than context and both are within the ranges above. Check environment overrides as well as the saved file.
- **Byte-limit or invalid JSON error:** inspect the relevant configured limit and model response behavior; a larger limit or a different model does not guarantee success.
- **Budget or step exhaustion:** distinguish the error from the agent's `budget_exhausted` status; review the limits and evidence rather than treating the result as completed.
- **Run blocked:** verify Docker Desktop, `sandbox_image` digest and runtime readiness with `workforce health`. The image is never pulled automatically. Do not bypass the gate or assume permissions, a worktree, or a working model provide a sandbox. See [security boundaries](../reference/security.md).