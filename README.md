# TRACE-TEL — Unified CDR, IPDR & Tower Dump Forensic Analysis Platform

> **Deployment Model:** Docker Compose (primary) · Bare-metal startup scripts (fallback)  
> **Network requirement:** None — 100% air-gapped, offline-first  
> **Target:** Indian law-enforcement investigators

---

## Overview

TRACE-TEL is a forensic decision-support application for authorised analysis of lawfully obtained or synthetic telecom records (CDR, IPDR, Tower Dumps). Outputs are observations for qualified human review, not proof or autonomous conclusions; generated certificates are drafts that require completion and review against current legal requirements by the responsible persons. The platform normalises records, supports explainable analysis, and preserves source traceability in an offline deployment.

Uploaded source files are retained in the evidence vault and linked to normalized working data. Header matching uses maintained aliases, not a guarantee that every operator layout is recognized; ambiguous or duplicate mappings must be resolved by an investigator. Optional OpenCelliD CSV imports are marked **ESTIMATED**, retain source metrics and provenance, and return the required CC BY-SA 4.0 attribution. They are community estimates, not verified operator records. OpenCelliD CDMA exports are rejected until SID/NID/BID identifiers are modeled. Review the [OpenCelliD license](https://docs.opencellid.org/docs/attribution) before redistributing any adapted data.

### Input data and normalization

CDR, IPDR, and tower-observation imports support CSV and XLSX, common delimiters, and metadata rows before headers. The mapper recognizes known aliases across operator layouts; uncertain or competing matches are left unresolved rather than guessed. Confirmed parser templates preserve the header row, delimiter, exact source-column mappings, and an IANA timezone for naive timestamps; uploads using a template reject files missing saved source headers, while additional/unmapped columns remain unresolved. Explicit timestamp offsets are honored, while naive timestamps use the template timezone or default to India Standard Time. Subscriber numbers are normalized to Indian E.164, and duration, IP, port, byte-count, and cell-ID fields are validated while original uploaded rows remain available for trace-back.

CSV and XLSX evidence is validated and hashed to disk, normalized in 10,000-row batches, and written as row-addressable Parquet parts; raw evidence is encrypted and integrity-checked as a stream. OpenCelliD/cell-site imports are applied in 500-row batches within one database transaction. Upload processing is serialized with other heavy forensic jobs and has a 15-minute processing deadline. `MAX_UPLOAD_SIZE_MB=500` is an input-byte ceiling, not a guarantee that every 500 MB file fits a particular deployment: adequate temporary/vault/Parquet disk space is required, XLSX shared-string tables can still consume memory, and legacy XLS files are limited to 8 MB (convert larger workbooks to XLSX or CSV). Large-scale capacity still needs testing against the deployment's actual files and storage.

Cell-site reference imports require a cell identifier (or complete OpenCelliD network identity) and coordinates, validate network/sector values, and retain the original file as `CELL_SITE` evidence. OpenCelliD exports have no single cell-ID column, so TRACE-TEL builds an internal composite key from radio, MCC, MNC, area, and cell identifiers; this is a reference key, not an operator-issued CGI.

**Key capabilities:**

| Capability | Detail |
|---|---|
| Multi-format ingestion | CSV/XLSX, common delimiters and preambles; conservative operator-header aliases; reusable exact-layout templates with timezone defaults |
| Canonical normalisation | E.164 MSISDNs, offset-aware UTC timestamps, duration units, IPDR addresses/ports/byte counts, and cell IDs with row-level quality flags |
| Case analytics | Case-scoped quality summary, subscriber timeline, top CDR contacts, IPDR destinations, tower observations, hourly/night charts, silent-gap & short-burst detectors, multi-entity link graph, offline cell-site map with time-slider, and cross-subscriber comparison |
| Cross-dataset correlation | 5 deterministic, bounded rules (SIM swap, co-location, CDR↔tower sync, CDR↔IPDR burst, common contact bridge), with source references, rule/status triage filters, and analyst review |
| Tamper-evident audit log | SHA-256 hash-chained append-only log; `/audit/verify` chain check endpoint and `/audit` Audit Chain UI viewer |
| Investigator workflows | Cookie-authenticated case management, one-click Operation Midnight demo loader, drag-and-drop evidence & cell-site upload, parser-template selection, mapping confirmation, quality review, Intel Studio, Case Logbook (notes & entity bookmarks), and reports |
| Report outputs | Persisted PDF/XLSX artifacts with evidence hashes, source-linked findings, analyst review metadata, limitations, and integrity-checked authorized downloads |

Analytics are deterministic decision-support outputs, not proof or an autonomous conclusion. Date/time filters are entered in local time and applied as UTC; exported CSV cells are escaped against formula injection. Oversized correlation/report requests are rejected rather than silently truncated. Offline MapLibre GL tower/sector visualizations render entirely from local GeoJSON and case-linked cell-site references without external tile calls, and explicitly label tower observations as coverage estimates rather than precise GPS coordinates.

### Report artifact handling

Reports are generated for an authorized case and recorded with the generating user, application version, manifest, and artifact SHA-256. Manifest contents remain server-side; report metadata exposes only whether signatures are available. Artifacts are written atomically under `REPORT_PATH` (Docker volume `/app/data/reports`); PostgreSQL protects report records from update/delete, and downloads verify the file hash before returning bytes. XLSX values are protected against spreadsheet-formula injection. PDF generation requires the native WeasyPrint runtime libraries; if unavailable, the API reports a generation error and does not create a report record.

---

## Quick Start — Docker Compose

### Prerequisites
- Docker ≥ 24.0 with Compose v2 (`docker compose` — not `docker-compose`)
- Windows: Docker Desktop with the WSL 2 backend enabled
- 8 GB RAM recommended
- Optional: local `.mbtiles` data for the future map workflow (see [Map Tile Setup](#map-tile-setup))

### 1. Clone the repository and create `.env`

On Windows PowerShell:
```powershell
git clone https://github.com/Amank-rise/Trace-TEL.git
Set-Location Trace-TEL
Copy-Item .env.example .env
```

On Linux or macOS:
```bash
git clone https://github.com/Amank-rise/Trace-TEL.git
cd Trace-TEL
cp .env.example .env
```

Edit `.env` before starting Docker:

- Replace all `CHANGE_ME` and `CHANGE_THIS` values. Choose unique values for
  `POSTGRES_PASSWORD`, `APP_DATABASE_PASSWORD`, and
  `MIGRATION_DATABASE_PASSWORD`. Keep the app and migration passwords in their
  matching `DATABASE_URL_DOCKER` and `MIGRATION_DATABASE_URL_DOCKER` URLs.
- Set `JWT_SECRET` to a random 64-character hexadecimal value. For example, if
  Python is installed: `python -c "import secrets; print(secrets.token_hex(32))"`.
- The template enables `ENCRYPT_AT_REST`. Set a separate random
  `STORAGE_ENCRYPTION_KEY` (64 hexadecimal characters) and keep a secure backup
  of it; without the key, encrypted evidence and reports cannot be recovered.
- On a fresh database, set `INITIAL_ADMIN_PASSWORD` to a unique password with
  at least 16 characters, including lowercase, uppercase, numeric, and special
  characters. The initial login is username `admin`; there is no default
  password.
- The template sets `AUTH_COOKIE_SECURE=false` for loopback-only local HTTP.
  Use HTTPS and set it to `true` when serving the application over HTTPS.

Do not commit or share `.env`; it contains deployment credentials and keys.

### 2. Build and start the services

Run these commands from the repository root with Docker Desktop / Docker
running. Compose builds the backend, frontend, and PostGIS images; the migration
service completes before the API starts.

```bash
docker compose --env-file .env -f docker/docker-compose.yml up --build -d
docker compose --env-file .env -f docker/docker-compose.yml ps
```

### 3. Check health and open the application

On Windows PowerShell:
```powershell
Invoke-RestMethod http://127.0.0.1:8000/api/v1/health
```

On Linux or macOS:
```bash
curl http://127.0.0.1:8000/api/v1/health
```

Open the frontend at <http://127.0.0.1:3000> and sign in as `admin` using the
`INITIAL_ADMIN_PASSWORD` set above. API documentation is disabled by default;
set `EXPOSE_API_DOCS=true` in `.env` only when needed.

For startup errors, inspect the service logs:
```bash
docker compose --env-file .env -f docker/docker-compose.yml logs --tail=100 migrate backend postgres
```

To stop the services without deleting case data:
```bash
docker compose --env-file .env -f docker/docker-compose.yml down
```

Back up existing databases before upgrading. An unversioned database created by
older releases is not auto-stamped: review its schema and apply an explicit
Alembic baseline before starting the migrated backend. Startup stops if the
migration command fails. On a fresh Docker volume, the PostgreSQL init script
creates a non-superuser migration owner and a restricted app role; the backend
receives only the app connection, while the separate migration service receives
the owner connection. For an existing Docker volume, first back it up and set
the two role URLs/passwords in `.env`. From the repository root, stop the
backend and frontend with
`docker compose --env-file .env -f docker/docker-compose.yml stop backend frontend`,
then start only PostgreSQL with
`docker compose --env-file .env -f docker/docker-compose.yml up -d postgres`,
and run
`docker compose --env-file .env -f docker/docker-compose.yml exec -e POSTGRES_USER=YOUR_EXISTING_ADMIN_ROLE postgres sh /docker-entrypoint-initdb.d/10-init-app-role.sh`
once, using the existing volume's PostgreSQL administrator role. Then start the
full stack with the normal Compose command above. The script transfers
administrator-owned application tables, sequences, and views to
`tracetel_migrator`, then applies the restricted runtime grants.

The backend runs as the unprivileged `tracetel` user (UID 1000). Its startup
checks that the evidence, analytical, report, and signing-key volumes are
owned and accessible by that user; fresh named volumes inherit the image's
ownership. Back up and migrate ownership on volumes created by older
root-running deployments before starting the updated backend.

**Service ports after startup:**

| Service | URL |
|---|---|
| Frontend (React) | http://127.0.0.1:3000 |
| Backend health | http://127.0.0.1:8000/api/v1/health |
| PostgreSQL | 127.0.0.1:5432 |
| TileServer GL (optional `maps` profile) | http://127.0.0.1:8080 |

---

## Quick Start — Bare Metal (Linux / macOS)

### Prerequisites
- Python 3.12+
- Node.js 20+
- PostgreSQL 16 with PostGIS extension

```bash
cp .env.example .env     # Edit database role URLs/passwords and JWT_SECRET
chmod +x start_local.sh
./start_local.sh
```

For bare-metal deployments, configure `DATABASE_URL` with the restricted
`tracetel_app` role and `MIGRATION_DATABASE_URL` with the separate
`tracetel_migrator` owner role. Apply the PostgreSQL role and default-privilege
setup in `docker/init-app-role.sh` using a database administrator, then use the
same two URLs in `.env`. Never use the administrator connection as the API
runtime connection.

### Windows

```bat
copy .env.example .env
start_local.bat
```

---

## Architecture

```
┌─────────────────────────────────────────────────────────┐
│                   Analyst Browser                        │
│  React 18 · TypeScript · React Router · Vite    │
│  Case workflows · TanStack Query · local API    │
└───────────────────────┬─────────────────────────────────┘
                        │ HTTP (localhost only)
┌───────────────────────▼─────────────────────────────────┐
│               FastAPI Backend (port 8000)                │
│  Pydantic v2 · JWT RBAC · Hash-chained Audit Log         │
│  Ingestion Engine · Polars Normaliser · DuckDB Analytics │
│  WeasyPrint PDF · OpenPyXL XLSX · NetworkX Graph         │
└──────────┬───────────────────────────┬──────────────────┘
           │ SQLAlchemy/psycopg2        │ DuckDB (in-process)
┌──────────▼──────────┐   ┌────────────▼─────────────────┐
│  PostgreSQL 16       │   │  Parquet files (Polars write) │
│  + PostGIS 3.4       │   │  Read by DuckDB for analytics │
│  Control-plane DB    │   │  data/analytical/case_*/     │
└─────────────────────┘   └──────────────────────────────┘
```

---

## Tech Stack

| Layer | Technology |
|---|---|
| **Frontend** | React 18, TypeScript 5, React Router 7, Vite 6, Tailwind CSS 3 |
| **UI components** | Radix UI primitives, Lucide icons |
| **Data tables** | TanStack Table v8 + Virtual v3 |
| **Graph** | Cytoscape.js 3.29 (interactive multi-entity link graph with Ring/Cluster/Hierarchy layouts and source-row drill-down) |
| **Map** | MapLibre GL 5 (air-gapped offline tower/sector map, timestamped trajectory playback, and qualified short-hop handover indicators; zero external tile calls) |
| **Charts** | Apache ECharts 6 (hourly/night IST activity, call duration distribution, IPDR protocol breakdown) |
| **State** | TanStack Query v5 (staleTime: Infinity), Zustand |
| **Backend** | Python 3.12, FastAPI 0.111, uvicorn |
| **Data models** | Pydantic v2, SQLAlchemy 2.0 |
| **Analytics** | Polars 0.20 (ingestion), DuckDB 0.10 (queries) |
| **Graph analysis** | NetworkX 3.3 |
| **Database** | PostgreSQL 16 + PostGIS 3.4 |
| **Migrations** | Alembic 1.13 |
| **Auth** | Argon2id (argon2-cffi), JWT HS256 (python-jose) |
| **PDF export** | WeasyPrint 62 + Jinja2 |
| **Excel export** | OpenPyXL 3.1 |
| **Geo** | Shapely 2.0 |
| **Testing** | pytest, pytest-asyncio, httpx, Playwright |

---

## Offline Map Tile Setup (optional vector basemap tiles)

The **Tower Map** view already renders cell-site locations, azimuth/beamwidth coverage sectors, and subscriber trajectories completely offline using MapLibre GL over a local graticule and GeoJSON layers. Optionally, the TileServer service can also serve locally supplied India-region `.mbtiles` tiles:

```bash
# Place a licensed local India-region .mbtiles file at:
frontend/public/tiles/india.mbtiles

# From the repository root, explicitly start the optional map service:
docker compose --env-file .env -f docker/docker-compose.yml --profile maps up -d tileserver
```

The map service is excluded from the default startup and uses only the supplied
tileset; it does not download demo tiles.

---

## Offline Distribution (USB/Air-gap)

```bash
chmod +x scripts/export_offline_bundle.sh
./scripts/export_offline_bundle.sh
# Produces: trace-tel-offline-bundle.tar.gz
# Transfer via USB and load on the air-gapped machine with:
#   docker load < trace-tel-offline-bundle.tar.gz (after extracting)
```

---

## Security Notes

- **CORS:** Only `localhost` origins are permitted. The wildcard (`*`) is explicitly forbidden.
- **JWT & Session Revocation:** A configured, non-placeholder secret is required. Access tokens last 15 minutes; refresh tokens last 7 days and rotate single-use. Logout and refresh immediately revoke `jti` tokens; login attempts are IP rate-limited and accounts lock after repeated failures. Cookies are `HttpOnly; SameSite=Strict`; `AUTH_COOKIE_SECURE` must be `true` behind HTTPS (only set `false` for loopback HTTP development).
- **2FA & PII Protection:** Optional offline RFC 6238 TOTP two-factor authentication (`/auth/mfa/*`), role-based PII masking for `AUDITOR`/`VIEWER` roles (`MASK_PII_FOR_VIEWERS`), configurable admin case isolation (`STRICT_ADMIN_CASE_ISOLATION`), and export approval gates (`REQUIRE_SUPERVISOR_EXPORT`).
- **Encryption at Rest & TLS:** When `ENCRYPT_AT_REST=true`, uploaded vault evidence, normalized Parquet files, MFA secrets, and generated report artifacts are sealed with AES-256-GCM bound to each case ID. Offline TLS certificate generation (`scripts/generate_local_tls.sh`) and HTTPS Nginx config (`frontend/nginx-tls.conf`) plus CSP/security headers and `Cache-Control: no-store` protect browser traffic.
- **Bootstrap:** No default admin password is provided. Set a unique `INITIAL_ADMIN_PASSWORD` before starting with an empty database. API docs (`/api/docs`) are disabled by default (`EXPOSE_API_DOCS=false`).
- **Network isolation:** Docker Compose binds published ports to `127.0.0.1`. Services use an internal application network plus a host-access bridge with outbound masquerading disabled.
- **Audit log:** SHA-256 hash-chained, append-only. PostgreSQL trigger prevents any `UPDATE`/`DELETE` on forensic tables.
- **Evidence vault:** Original uploaded files are stored immutably; never modified after write.
- **Reports:** Artifacts are case-authorized, stored atomically, and hash-checked on download. PDF creation requires native WeasyPrint libraries.
- **No external network calls:** Verified by Playwright test (`test_offline.spec.ts`).
- **Identifier analysis:** Case-scoped IMEI/number association summaries and common MSISDN/IMEI comparisons across selected tower dumps include source-file and row drill-down.
- **IPDR:** Ingestion validates IPv4/IPv6 addresses and preserves source/destination ports; split CDR date/time columns are combined without discarding the original values.

---

## Synthetic Bihar Test Fixtures

Generate local-only, fictional telecom CSV fixtures with deterministic scenario rows:

```powershell
python scripts\generate_indian_telecom_test_data.py
```

By default, files are written to `sample_data\`; pass `--output-dir` and `--seed` to choose another location or repeat a dataset. The generator creates 50 Bihar cell-site reference rows, 2,500 Airtel-style CDR rows with six preamble lines and 2% duplicate rows, two 5,000-row tower dumps, and 3,000 IPDR sessions with IPv6 source addresses. The planted relationships are test data only and must not be interpreted as real subscriber or location records.

---

## Running Tests

```bash
# Backend unit + integration tests
cd backend
pip install -e ".[dev]"
pytest ../tests/pytest/ -v --cov=app

# Frontend E2E (Playwright)
cd frontend
npx playwright install
npx playwright test ../tests/playwright/
```

---

## Sub-Task Implementation Status

| Sub-Task | Status | Description |
|---|---|---|
| 1 — Scaffold | Partial | Core Docker Compose services build and pass local health checks; production deployment, backup, and restore validation remain |
| 2 — Auth & Audit | Partial | Explicit bootstrap credentials, cookie authentication, RBAC, and hash-chain logging exist; local PostgreSQL migration and admin bootstrap are verified; concurrency testing remains |
| 3 — Synthetic Generator | Partial | Existing case generator plus deterministic Bihar CDR, IPDR, tower-dump, and cell-site fixture generator with planted test relationships |
| 4 — Ingestion Engine | Partial | CSV/XLSX detection, 25-row preamble scan, split-date/time CDR handling, IPv4/IPv6 and port validation, reusable templates, atomic evidence/derived writes, and cell-site provenance exist; live PostgreSQL rollback and deployment verification remain |
| 5 — Domain Analytics | In progress | Case-scoped summary, timeline, contact/IPDR/tower views, hourly/night charts, silent-gap & short-burst detectors, source-linked IMEI/number associations, common identifiers across selected tower dumps, offline timestamped trajectory playback, subscriber comparison, and bounded correlations exist; large-scale load testing remains |
| 6 — Correlation Engine | In progress | Five deterministic source-linked rules, triage filters, and analyst review APIs exist; live database concurrency testing remains |
| 7 — Responsive UI | In progress | Split-screen radar login, tactical sidebar shell, drag-and-drop evidence & cell-site intake, Intel Studio (ECharts, Cytoscape, offline MapLibre GL, IMEI Tracker, tower-dump comparison, Compare), Correlation Triage, Case Logbook, Audit Chain UI, one-click demo loader, and report downloads are implemented; browser E2E acceptance testing remains |
| 8 — Report Generator | In progress | Persisted PDF/XLSX artifacts, manifests, atomic storage, and hash-verified authorized downloads exist; live PostgreSQL and Docker PDF validation remain |
| 9 — Test Suite | In progress | 171 backend tests pass; frontend TypeScript/Vite build passes; local PostgreSQL 16 migration, WeasyPrint PDF, and HTTP endpoints verified; Chrome interactive QA passed across all views; Playwright browser E2E, adversarial, and performance validation remain |
| 10 — Documentation | In progress | Data caveats, report handling, and current implementation limits are documented; complete user and handover guides remain |

---

*TRACE-TEL is designed for authorised law-enforcement use only. All findings describe observations and must be reviewed by a qualified analyst before being relied upon in legal proceedings.*
