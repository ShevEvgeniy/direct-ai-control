# direct-ai-control

MVP system for Yandex Direct management.

**[Продолжить работу с Liberty](docs/handoff/START.md)** · [Опись](docs/handoff/INVENTORY.md) · [Восстановление](docs/handoff/RESTORE.md) · [Замена CRM и коллтрекинга](docs/handoff/PROVIDERS.md)

Автономный пример без ключей и сети — `python -B -m packages.portability demo --crm amocrm --tracking calltouch`. Для нового кабинета сначала прочитайте инструкцию выше. Старые настройки ниже относятся к исходному проекту.

## Phase plan

[План развития и сроки](docs/ROADMAP.md) · [Статус и очередь работ](docs/PROJECT_STATUS.md) · [Порядок запуска и KPI](docs/IMPLEMENTATION_PLAN.md)

### Phase 0 / 0.1 — ближайший приоритет

Проверить передачу подтверждённых заявок из CRM в Метрику и провести ручной пилот в РСЯ. Запись в Директ через приложение остаётся отключённой до Phase 2.

### Phase 1 — аналитика
- Collect performance data (Yandex Direct Reports; Metrika optional)
- Compute KPI snapshots (3h/6h/24h + baseline 7d_same_hours)
- Detect anomalies (WARN/CRIT) and send alerts
- Produce AI-assisted daily insights + structured recommendations
- Web UI: Dashboard / Incidents / Recommendations
- **No automatic changes to Direct (read-only)**
- **Phase 1 строго read-only для Direct: никаких методов/эндпоинтов, которые меняют кампании/ставки/бюджеты (только чтение и генерация рекомендаций).**

### Phase 2 (later)
- Approve-based applying changes via Direct API (pause/enable/bids/budget caps)
- Guardrails + audit log + rollback patterns

### Phase 3 — экономика рекламы

Оценивать кампании по марже после рекламных расходов после сверки финансовых данных.

## Proposed stack (MVP)
- Web: Next.js (React)
- API: FastAPI (Python)
- Worker: Python scheduler (collect -> aggregate -> detect -> recommend)
- Storage: PostgreSQL
- Queue/Cache: Redis
- Alerts: Telegram

## Local development
1) Env files:
- Copy root env: `.env.example` -> `.env`
- Copy per-service envs:
  - `apps/api/.env.example` -> `apps/api/.env`
  - `apps/worker/.env.example` -> `apps/worker/.env`
  - `apps/web/.env.example` -> `apps/web/.env`

2) Run:
- `docker compose -f infra/docker-compose.yml up -d --build`

3) Migrate:
- `docker compose -f infra/docker-compose.yml exec api alembic upgrade head`

4) Open:
- Web: http://localhost:3000
- API docs: http://localhost:8000/docs

## Repo structure
- apps/web      (Next.js UI)
- apps/api      (FastAPI)
- apps/worker   (scheduler + detectors + AI analyst)
- packages/shared (schemas/types)
- infra         (docker-compose, migrations)
- docs          (specs)

## Notes
- Секреты: реальные токены не коммитить; использовать только `.env.example`, а `.env` уже в `.gitignore`.
