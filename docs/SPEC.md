# MVP Spec — direct-ai-control (Phases 0–1)

## CRM conversions and manual pilot (Phases 0 and 0.1)

- Diagnose CRM coverage in read-only mode over 28 complete days. Report missing IDs, incomplete samples and status histories by channel.
- Prefer a verified native integration. Use a custom sender only for documented gaps. One sender owns each event.
- Count the first qualification once per business request across leads and deals. Verify replay safety and reconcile two cycles before a manual network pilot.
- Direct API access remains read-only through Phase 1. Phase 1 consumes verified outcomes for reporting. Monitoring development can proceed independently.
- See [acceptance criteria](IMPLEMENTATION_PLAN.md) and [engineering backlog](BACKLOG.md).

## Goal
Build a safe system that:
1) Collects Yandex Direct performance data (Reports).
2) Computes KPI snapshots: 3h / 6h / 24h and baseline: 7d_same_hours.
3) Detects anomalies (WARN/CRIT) and sends alerts.
4) Produces AI-assisted insights and structured recommendations.
5) Shows results in a web UI.

**Phase 1 MUST NOT apply any changes to Yandex Direct.**  
(Only recommendations + incidents + alerts.)

## Scope

### Included (Phase 1)
- Data ingestion:
  - Yandex Direct Reports (required)
  - Yandex Metrika (optional, recommended for conversions)
- KPI snapshots:
  - spend, clicks, impressions, ctr, cpc, conversions, cr, cpa
- Baseline:
  - 7d_same_hours (same hour-of-day over last 7 days)
- Anomalies (MVP):
  - Spend spike (WARN/CRIT)
  - Budget pacing (WARN/CRIT) if daily cap exists
  - Conversion drop / CR drop (WARN/CRIT)
  - CPA spike (WARN/CRIT) if conversions >= min
  - CPC jump (WARN/CRIT)
  - CTR crash (WARN/CRIT) with impressions minimum
  - Tracking outage suspected (WARN/CRIT): clicks high + conversions 0 + baseline CR above threshold
  - Segment sink (daily): device/region/placement consumes budget with poor CPA
- Alerts:
  - Telegram (primary)
- UI pages:
  - Dashboard (KPI overview)
  - Incidents (anomaly list + details)
  - Recommendations (AI + detector outputs)

### Excluded (Phase 1)
- Applying changes (bids/budgets/pause) via Direct API
- Keyword expansion / negative keywords automation
- Creative generation / A/B automation
- Full ML bidding optimization
- Duplicate CRM exports from the monitoring worker (delivery belongs to Phase 0)

## Architecture (monorepo)
- /apps/web        Next.js UI
- /apps/api        FastAPI (REST)
- /apps/worker     Python scheduler + collectors + aggregations + detectors + AI analyst
- /packages/shared Shared types + JSON schemas
- /infra           docker-compose, migrations, local ops

## Data model (Phase 1)
- accounts
- direct_entities (campaign/adgroup/keyword metadata)
- kpi_snapshots (aggregates per scope/window/segment)
- incidents (anomaly events)
- recommendations (AI/detector outputs)
- audit_log (reserved for Phase 2; can be created but unused)

## KPI windows and baseline
- Current windows: 3h, 6h, 24h
- Baseline: 7d_same_hours
- Minimum volume filters to prevent noise:
  - min_spend (default: 30–50 account currency)
  - min_clicks (default: 30; outage detector: 80–150)
  - min_conversions (default: 5 for CPA spike)

## Anomaly thresholds (defaults)
- Spend spike:
  - WARN: spend >= 1.6x baseline and clicks >= min_clicks and spend >= min_spend
  - CRIT: spend >= 2.2x baseline and clicks >= min_clicks and spend >= 2*min_spend
- Budget pacing (if budget known):
  - WARN: spent > 70% budget while < 50% day passed
  - CRIT: spent > 85% budget while < 60% day passed
- Conversion/CR drop:
  - WARN: CR <= 0.7x baseline and clicks >= min_clicks
  - CRIT: CR <= 0.4x baseline and clicks >= min_clicks
- CPA spike:
  - WARN: CPA >= 1.5x baseline and conversions >= min_conversions
  - CRIT: CPA >= 2.0x baseline and conversions >= min_conversions

## Business scope / Границы проекта

Only CONFIRMED MIKIZOL records may enter attribution matching for optimization. TD_VZTM is restricted to authorized aggregate Roistat reporting. Exclude it from CRM investigations, recommendations, campaign changes and conversion uploads. Exclude unknown, conflicting and tentative records from optimization.
