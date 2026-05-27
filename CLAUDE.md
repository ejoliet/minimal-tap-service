# CLAUDE.md — Minimal TAP 1.1 Service

Agent briefing for continuing development of this codebase.

---

## What This Is

A standards-compliant **TAP 1.1** (Table Access Protocol) service per the
[IVOA spec](https://github.com/ivoa-std/TAP).  TAP is the standard VO protocol
for SQL-like queries against astronomical catalogs returned as VOTable XML.

Single-file Python implementation: `tap_server.py`.  
Backend: SQLite (`tap.db`, auto-created).  
Catalog: `catalog.stars` — 20 brightest stars (id, name, ra, dec, mag_v, sptype).

---

## Architecture (current)

```
tap_server.py
│
├── init_db()          — creates tap.db, seeds TAP_SCHEMA.* + catalog.stars
├── adql_to_sqlite()   — ADQL → SQLite SQL translator (TOP N, schema.table mapping, INNER JOIN)
├── run_query()        — executes translated SQL, returns col names + rows
├── rows_to_votable()  — builds VOTable 1.4 XML string from result rows
├── error_votable()    — builds VOTable ERROR response
├── _job_xml()         — builds UWS job XML; uses dynamic request.host for result URLs
│
│   Each endpoint is registered at BOTH /tap/<path> AND /<path> (root alias).
│   Firefly and other clients that strip the base path get 200 on all endpoints.
│
├── GET/POST /tap/sync,  /sync              — synchronous ADQL query → VOTable
├── GET/POST /tap/async, /async             — create/list UWS jobs
├── GET/POST /tap/async/<id>/phase,  ...    — poll or trigger job execution
├── GET      /tap/async/<id>/results/result, ... — fetch completed result
├── GET      /tap/async/<id>/error,  ...    — fetch job error
├── GET      /tap/capabilities,  /capabilities — VOSI capabilities XML
├── GET      /tap/availability,  /availability — VOSI availability XML
└── GET      /tap/tables,        /tables       — VOSI tableset XML (from TAP_SCHEMA)
```

**ADQL table name mapping** (`adql_to_sqlite()`):

| ADQL name | SQLite table |
|---|---|
| `TAP_SCHEMA.schemas` | `tap_schema_schemas` |
| `TAP_SCHEMA.tables` | `tap_schema_tables` |
| `TAP_SCHEMA.columns` | `tap_schema_columns` |
| `TAP_SCHEMA.keys` | `tap_schema_keys` |
| `TAP_SCHEMA.key_columns` | `tap_schema_key_columns` |
| `catalog.stars` | `catalog_stars` |

To add a new catalog table, add it to `TABLE_MAP` in `adql_to_sqlite()` and register it in `init_db()` under `tap_schema_tables` and `tap_schema_columns`.

---

## Running

### Prerequisites

```bash
# Python 3.11+ required
uv venv          # create venv (already exists: skip if .venv present)
source .venv/bin/activate
uv pip install flask
```

### Start

```bash
python tap_server.py
# → TAP service at http://localhost:8081/tap
```

Port is `PORT = 8081` (line 17 of tap_server.py). Change if needed.  
`tap.db` is created next to the script on first run.

### Quick Smoke Tests

```bash
# Sync query — top 5 brightest stars (with /tap prefix)
curl http://localhost:8081/tap/sync \
  -d "LANG=ADQL&QUERY=SELECT TOP 5 name,ra,dec,mag_v FROM catalog.stars ORDER BY mag_v"

# Same via root alias (no /tap prefix — Firefly style)
curl 'http://localhost:8081/sync?REQUEST=doQuery&LANG=ADQL&QUERY=SELECT+TOP+5+name,ra,dec,mag_v+FROM+catalog.stars+ORDER+BY+mag_v'

# List tables
curl http://localhost:8081/tap/sync \
  -d "LANG=ADQL&QUERY=SELECT table_name FROM TAP_SCHEMA.tables"

# Column metadata
curl http://localhost:8081/tap/sync \
  -d "LANG=ADQL&QUERY=SELECT column_name,datatype,ucd FROM TAP_SCHEMA.columns WHERE table_name='catalog.stars'"

# JOIN across TAP_SCHEMA (Firefly discovery query)
curl 'http://localhost:8081/sync?REQUEST=doQuery&LANG=ADQL&QUERY=SELECT+*+FROM+TAP_SCHEMA.schemas+INNER+JOIN+TAP_SCHEMA.tables+ON+TAP_SCHEMA.tables.schema_name%3DTAP_SCHEMA.schemas.schema_name'

# Async workflow
JOB=$(curl -si http://localhost:8081/tap/async \
  -d "LANG=ADQL&QUERY=SELECT * FROM catalog.stars" \
  | grep Location | awk '{print $2}' | tr -d '\r')
curl -s "${JOB}/phase"                         # PENDING
curl -s -X POST "${JOB}/phase" -d "PHASE=RUN"  # trigger
sleep 1
curl -s "${JOB}/phase"                         # COMPLETED
curl -s "${JOB}/results/result"                # VOTable

# VOSI endpoints (both prefixes work)
curl http://localhost:8081/tap/capabilities
curl http://localhost:8081/capabilities
curl http://localhost:8081/tap/availability
curl http://localhost:8081/tap/tables
```

### Validate with pyvo (optional)

```python
import pyvo
svc = pyvo.dal.TAPService("http://localhost:8081/tap")
results = svc.search("SELECT TOP 5 * FROM catalog.stars")
print(results.to_table())
```

---

## TAP 1.1 Compliance Status

### Implemented (MUST)

- [x] `POST /tap/sync` — synchronous queries, ADQL, VOTable output
- [x] `POST /tap/async` — UWS job creation (PENDING → QUEUED → EXECUTING → COMPLETED/ERROR)
- [x] `/tap/async/<id>/phase` GET + POST (RUN trigger)
- [x] `/tap/async/<id>/results/result` — VOTable result retrieval
- [x] `/tap/capabilities` — standardID `ivo://ivoa.net/std/TAP`
- [x] `/tap/availability` — VOSI availability
- [x] `TAP_SCHEMA.*` — all 5 required tables queryable via ADQL
- [x] `LANG=ADQL` support
- [x] `QUERY` parameter
- [x] `MAXREC` parameter (maps to LIMIT)
- [x] `TOP N` in ADQL (maps to LIMIT N)
- [x] VOTable 1.4 output with QUERY_STATUS INFO element
- [x] Error VOTable on query failure

### Implemented (SHOULD)

- [x] `/tap/tables` — VOSI tableset XML
- [x] `FORMAT`/`RESPONSEFORMAT` parameter accepted (ignored, always VOTable)
- [x] `REQUEST=doQuery` parameter validated in `sync()` (TAP DAL requirement)
- [x] Root-level aliases — all endpoints respond at both `/tap/<path>` and `/<path>`
- [x] Dynamic `accessURL` in capabilities — uses `request.host`, not hardcoded `localhost`
- [x] `INNER JOIN` on TAP_SCHEMA tables — verified via regex table-name substitution

### NOT YET IMPLEMENTED

See "Roadmap" section below for prioritized backlog.

---

## Roadmap — Next Steps

### P0 — Required for real compliance

| # | Item | Notes |
|---|---|---|
| 1 | **Multiple output formats** | CSV, TSV via `RESPONSEFORMAT`. Parse `application/x-votable+xml`, `text/csv`, `text/tab-separated-values`. Route in `sync()` before returning. |
| 2 | **UPLOAD parameter** | Allow clients to POST a VOTable as `TAP_UPLOAD.tablename`, load into temp SQLite table, query it, drop after. DALI spec §4. |
| 3 | **Persistent async jobs** | Current jobs dict lost on restart. Store in `tap_db` table `async_jobs(id, phase, query, lang, result_path, error, created, destroyed)`. |
| 4 | **UWS destruction time** | Jobs must auto-expire. Add `destruction` column; background thread prunes expired jobs + result files. |
| 5 | **ADQL geometry functions** | `CONTAINS`, `POINT`, `CIRCLE`, `BOX`, `INTERSECTS` → map to SQLite `spatialite` extension or implement bounding-box prefilter. |

### P1 — Scale & production

| # | Item | Notes |
|---|---|---|
| 6 | **Replace Flask dev server** | Use `gunicorn` or `uvicorn` + `fastapi` migration. `gunicorn -w 4 tap_server:app`. |
| 7 | **Replace SQLite with PostgreSQL** | Change `get_db()` to use `psycopg2`. ADQL translator needs `TOP N → LIMIT N` (already done), `SCHEMA.table` quoting. Add `pg_sphere` for geometry. |
| 8 | **Connection pooling** | Use `SQLAlchemy` engine with pool. Current `sqlite3.connect()` per request is fine for SQLite, breaks under concurrent load with Postgres. |
| 9 | **Async job queue** | Replace threads with `celery` + Redis broker. Enables multi-worker deployments. |
| 10 | **Result storage** | Write async results to disk (or S3/object store) keyed by job_id rather than keeping in memory. Return redirect URL. |

### P2 — VO ecosystem integration

| # | Item | Notes |
|---|---|---|
| 11 | **IVOA Registry record** | Publish VOResource XML so VO clients can discover this service via `registry.ivoa.net`. Requires `TAPRegExt` capability block with output formats, data models, language versions. |
| 12 | **ObsCore table** | Add `ivoa.ObsCore` table following `ObsCore 1.1` data model. Required to interoperate with TOPCAT, Aladin discovery. |
| 13 | **SSO / auth** | Add `X-509` or `cookie` auth per IVOA SSO standard. Protected tables only visible after auth. Advertise in capabilities. |
| 14 | **DALI examples endpoint** | `GET /tap/examples` returning XHTML with embedded ADQL examples (RDFa markup per DALI §2.3). |
| 15 | **`/tap/async/<id>` DELETE** | UWS requires DELETE to abort/remove jobs. |

### P3 — ADQL translator improvements

Current translator (`adql_to_sqlite`) is regex-based and fragile. For production:

| # | Item |
|---|---|
| 16 | Parse with `antlr4` ADQL grammar (grammar at `github.com/ivoa-std/ADQL`) |
| 17 | ~~Handle `JOIN` correctly~~ — INNER JOIN works via regex substitution; OUTER JOIN, UNION, subqueries still fragile |
| 18 | Map ADQL type system to backend types at parse time |
| 19 | Validate column/table names against TAP_SCHEMA before execution |
| 20 | Reject or rewrite dangerous SQL (DROP, INSERT, UPDATE, etc.) |

---

## Key Files

| File | Purpose |
|---|---|
| `tap_server.py` | Entire service — Flask app, DB init, ADQL translator, VOTable builder, all endpoints |
| `tap.db` | SQLite database — auto-created; delete to reset |
| `requirements.txt` | `flask>=3.0` |
| `CLAUDE.md` | This file |

---

## Code Conventions

- Single-file design intentional for minimal-impl stage. Split into modules only when adding P1+ features.
- `get_db()` opens new connection per request (fine for SQLite, replace at P1).
- `init_db()` is idempotent — safe to call on every startup.
- `TABLE_MAP` list in `adql_to_sqlite()` is the canonical registry of queryable tables.
- `adql_to_sqlite()` regex substitution handles `schema.table.column` qualified refs correctly — `\b` word-boundary fires on `.` so JOIN ON clauses translate properly.
- VOTable type inference: `_guess_type()` inspects first non-null Python value per column. Replace with TAP_SCHEMA lookup at P1.
- Port/host config at top of file: `PORT = 8081`, `BASE = "/tap"`.
- `capabilities()` uses `request.host` for `accessURL` — correct for both local and remote clients.
- Every endpoint registered twice: `BASE + path` and bare `path`. Clients that configure the service URL with or without `/tap` suffix both work.
- `sync()` accepts `REQUEST=doQuery` (required by TAP DAL spec); absent REQUEST defaults to `doQuery` for backward compat. Any other value returns an error VOTable.

---

## Standards References

- TAP 1.1 spec source: https://github.com/ivoa-std/TAP
- UWS 1.1: https://www.ivoa.net/documents/UWS/
- VOSI 1.1: https://www.ivoa.net/documents/VOSI/
- DALI 1.1: https://www.ivoa.net/documents/DALI/
- VOTable 1.4: https://www.ivoa.net/documents/VOTable/
- ADQL 2.1: https://github.com/ivoa-std/ADQL
- ObsCore 1.1: https://www.ivoa.net/documents/ObsCore/
- TAPRegExt: https://www.ivoa.net/documents/TAPRegExt/

---

## Testing with Real VO Clients

```bash
# TOPCAT (Java): File → Open TAP service → http://localhost:8081/tap
# pyvo:
python3 -c "
import pyvo
svc = pyvo.dal.TAPService('http://localhost:8081/tap')
print(svc.tables['catalog.stars'].columns)
r = svc.search('SELECT * FROM catalog.stars WHERE mag_v < 0.5')
print(r.to_table())
"
```
