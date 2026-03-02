# OpenHands E2E Runner

CLI genérica para ejecutar tareas con OpenHands sobre **cualquier repo local**, guardando evidencia reproducible:

- snapshots (`git diff`, `git status`)
- verificación por comandos (`--verify-cmd` o desde dataset)
- registro en CSV (incluye `total_cost_usd` sumado desde `router_metrics.jsonl`)
- soporte para comparar `smart-router` vs `baseline`

## Instalación

```bash
cd openhands-e2e-runner
pip install -e .
```

If you prefer installing isolated, use `pipx install .`.

## Requisitos

- Python 3.10+
- Variables de entorno:
  - `LLM_BASE_URL` (endpoint OpenAI-compatible; p.ej. tu LiteLLM proxy)
  - `LLM_API_KEY` (key para ese endpoint)

## Baseline vs smart-router (dos ejecuciones)

```bash
export LLM_BASE_URL="http://localhost:4000"
export LLM_API_KEY="sk-..."

oh-run compare \
  --workspace "/ruta/a/tu/repo" \
  --task "Añade un target make para reiniciar solo un servicio y actualiza make help." \
  --smart-model "litellm_proxy/smart-router" \
  --baseline-model "litellm_proxy/gpt-5-mini" \
  --verify-cmd "make help" \
  --results-csv "./artifacts/RESULTS.csv" \
  --snapshot-dir "./artifacts" \
  --metrics-path "/ruta/al/router_metrics.jsonl"

Tip: si exportas `ROUTER_METRICS_PATH`, no necesitas `--metrics-path`.
```

## Dataset (Markdown) + compare

```bash
oh-run dataset-compare \
  --workspace "/ruta/a/tu/repo" \
  --dataset "./examples/TICKETS_DATASET.md" \
  --ticket "T-003" \
  --smart-model "litellm_proxy/smart-router" \
  --metrics-path "/ruta/al/router_metrics.jsonl" \
  --results-csv "./artifacts/RESULTS.csv" \
  --snapshot-dir "./artifacts"
```

## OpenHands UI (opcional, Docker)

Este repo incluye un `docker/openhands-docker-compose.yaml` para levantar la UI de OpenHands:

```bash
cd docker
cp ../.env.example .env
# edita HOST_WORKSPACE_PATH y LLM_* según tu entorno
docker compose up -d
```

Abrir `http://localhost:3000`.

## Publish

See `PUBLISHING.md`.
