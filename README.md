# EpiDash – AI-Native Epidemiological Analytics Engine (prototype)

Implements the EpiDash PRD with **synthetic data**: FastAPI backend + Streamlit front end (Plotly charts, Leaflet map via folium), SQLite storage.
Everything is descriptive surveillance support. Signals are review prompts, **not outbreak declarations**.

## Run in VS Code (Windows / macOS / Linux)
Requires Python 3.10+.

```bash
python -m venv .venv
# Windows: .venv\Scripts\activate        macOS/Linux: source .venv/bin/activate
pip install -r requirements.txt
python run_all.py
```
* UI: http://localhost:8501   * API docs (Swagger): http://localhost:8000/docs

Or press **F5** in VS Code and choose **"EpiDash (API + UI)"** (select the `.venv` interpreter first).
Manual alternative, two terminals: `uvicorn backend.main:app --port 8000` and `streamlit run frontend/app.py`.

The first API start creates `data/epidash.db` and seeds 3 years of weekly synthetic dengue and malaria data for 13 Andhra Pradesh
districts (dates are relative to today). Delete `data/epidash.db*` to reset.

## Demo accounts (password `EpiDash@2026`)
| user | role | what to try |
|---|---|---|
| viewer | program administrator | small counts (<3) suppressed; no AI, no export |
| analyst | epidemiologist | explorer, Ask EpiDash, forecasts, draft reports, dismiss/assign signals |
| analyst_krishna | district analyst | scoped to Krishna + Guntur; other districts return 403 (UI, API, AI, reports) |
| approver | surveillance lead | approve/return reports, verify/close signals, manage thresholds |
| steward | data steward | import wizard, quarantine review, publish snapshots |
| admin | workspace admin | users/roles/scope, audit log; **no** access to health data |

## PRD coverage
| PRD area | Where |
|---|---|
| Screens: Overview, Explorer, District detail, Investigations, Forecast studio, Ask EpiDash, Reports, Data quality, Administration | `frontend/views/` |
| Metric registry, incidence/positivity/change/completeness rules, "Not calculable", provisional weeks | `backend/metrics.py` |
| Import: CSV/XLSX, mapping, validate/quarantine, immutable snapshots, revisions (FR01-02) | `backend/ingestion.py` |
| Versioned threshold rules, deduplicated signals, cooldown, preview before activation, lifecycle (FR06-07) | `backend/signals.py` |
| Role + geography permissions, audit log, 401/403/409/422/429 errors (FR11) | `backend/security.py`, `backend/main.py` |
| Evidence-grounded AI: plan, tool calls, evidence record, refusals, injection guard (FR08) | `backend/assistant.py` |
| Forecast eligibility + rolling-origin backtest + WIS/coverage release gates (FR12) | `backend/forecast.py` |
| Draft > review > approved workflow, no self-approval, versioned DOCX/MD export (FR09-10) | `backend/reports.py` |
| Small-cell suppression with complementary cell | `metrics.suppress` |

## Layout
```
backend/   main.py (app) · routes/ (data, ops, admin) · metrics · ingestion · signals · forecast · assistant · reports · security · seed
frontend/  app.py (login, nav, filters) · views/ (one file per screen) · maps.py · ui.py · api.py
tests/     pytest suite (python -m pytest -q tests)
data/      SQLite DB created at first run; optional geo/districts.geojson
```

## Real district boundaries (optional)
Put a GeoJSON file at `data/geo/districts.geojson` whose features have a property `geography_code` (AP01..AP13). The map then draws
polygons coloured by the chosen metric. Without it, districts are shown as proportional symbols at approximate centroids.

## Using your own data
Open **Data quality > Import wizard** as `steward`, download the CSV template, upload, map columns, review quarantined rows, publish.
Required columns: `disease_code, geography_code, period_start (Monday), new_cases`. Add new diseases/geographies in `backend/seed.py` before importing.

## Optional LLM
Without an API key, Ask EpiDash uses a rule-based planner (fully offline). If `ANTHROPIC_API_KEY` is set, an LLM may *only* map an
unrecognised question to an allow-listed intent; all numbers still come from the deterministic services.

## Known limitations (prototype, not production)
* Synthetic data; not validated against real surveillance data. Demo passwords and in-memory sessions are for local use only.
* SQLite, no SSO/MFA, no malware scanning, no object storage, no scheduled connectors, desktop-first English UI.
* Ask EpiDash supports 5 question types; requests cannot be cancelled mid-run; forecasts cannot simulate historical data-revision leakage
  (only the latest snapshot is stored). Release-gate thresholds are PRD pilot defaults to be validated by an epidemiologist.
* Complementary small-cell suppression is simple (hides one extra cell); review before using real small counts.
* Accessibility targets (WCAG 2.2 AA) are designed for but not formally tested.

## Deploy on Render

1. Push this repository to GitHub.
2. In Render, choose **New → Blueprint** and select the repository.
3. Render will create:
   - `epidash-api` — FastAPI backend and Swagger docs
   - `epidash-ui` — Streamlit interface
4. After deployment, open the `epidash-ui` URL.

If a custom service name is used, set `EPIDASH_API_URL` on `epidash-ui` to the public HTTPS URL of `epidash-api`.

The free/demo database is stored locally and may reset when a free Render instance restarts or redeploys. For persistent demo data, attach a Render disk to `epidash-api` at `data` and use a paid plan that supports disks.
