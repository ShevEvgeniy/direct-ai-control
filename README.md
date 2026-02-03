# direct-ai-control

MVP system for Yandex Direct management.

## Phase plan
### Phase 1 (now)
- Collect performance data (Yandex Direct Reports; Metrika optional)
- Compute KPI snapshots (3h/6h/24h + baseline 7d_same_hours)
- Detect anomalies (WARN/CRIT) and send alerts
- Produce AI-assisted daily insights + structured recommendations
- Web UI: Dashboard / Incidents / Recommendations
- **No automatic changes to Direct (read-only)**

### Phase 2 (later)
- Approve-based applying changes via Direct API (pause/enable/bids/budget caps)
- Guardrails + audit log + rollback patterns

## Proposed stack (MVP)
- Web: Next.js (React)
- API: FastAPI (Python)
- Worker: Python scheduler (collect -> aggregate -> detect -> recommend)
- Storage: PostgreSQL
- Queue/Cache: Redis
- Alerts: Telegram

## Local development (planned)
1) Copy env:
   - Windows (PowerShell): `Copy-Item .env.example .env`
   - macOS/Linux: `cp .env.example .env`

2) Run:
   - `docker compose up -d --build`

3) Open:
- Web: http://localhost:3000
- API docs: http://localhost:8000/docs

## Repo structure (planned)
- apps/web      (Next.js UI)
- apps/api      (FastAPI)
- apps/worker   (scheduler + detectors + AI analyst)
- packages/shared (schemas/types)
- infra         (docker-compose, migrations)
- docs          (specs)
