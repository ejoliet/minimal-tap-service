#!/usr/bin/env python3
"""
Minimal TAP 1.1 server
  Backend : SQLite (tap.db, auto-created on first run)
  Catalog : catalog.stars  (20 brightest stars)
  Async   : in-memory job store (lost on restart)

Install : pip install flask
Run     : python tap_server.py
Query   : curl http://localhost:8080/tap/sync \
            -d "LANG=ADQL&QUERY=SELECT TOP 5 * FROM catalog.stars"
"""

import os, re, sqlite3, uuid, threading
import xml.etree.ElementTree as ET
from collections import defaultdict
from flask import Flask, request, Response, redirect

PORT = 8081
BASE = "/tap"
DB   = os.path.join(os.path.dirname(os.path.abspath(__file__)), "tap.db")

app       = Flask(__name__)
JOBS      = {}
JOBS_LOCK = threading.Lock()

# ── catalog seed ──────────────────────────────────────────────────────────────
STARS = [
    (1,  "Sirius",      101.2872, -16.7161, -1.46, "A1V"),
    (2,  "Canopus",      95.9880, -52.6958, -0.72, "F0Ib"),
    (3,  "Rigil Kent",  219.8990, -60.8340, -0.27, "G2V"),
    (4,  "Arcturus",    213.9153,  19.1824, -0.04, "K1.5III"),
    (5,  "Vega",        279.2347,  38.7837,  0.03, "A0Va"),
    (6,  "Capella",      79.1722,  45.9980,  0.08, "G5III"),
    (7,  "Rigel",        78.6345,  -8.2016,  0.12, "B8Ia"),
    (8,  "Procyon",     114.8255,   5.2250,  0.38, "F5IV"),
    (9,  "Achernar",     24.4288, -57.2368,  0.46, "B3Vpe"),
    (10, "Betelgeuse",   88.7929,   7.4071,  0.50, "M2Ia"),
    (11, "Hadar",       210.9560, -60.3730,  0.61, "B1III"),
    (12, "Altair",      297.6958,   8.8683,  0.77, "A7V"),
    (13, "Acrux",       186.6496, -63.0990,  0.77, "B0.5IV"),
    (14, "Aldebaran",    68.9802,  16.5093,  0.85, "K5III"),
    (15, "Antares",     247.3519, -26.4322,  0.96, "M1.5Ib"),
    (16, "Spica",       201.2982, -11.1613,  1.04, "B1V"),
    (17, "Pollux",      116.3290,  28.0260,  1.14, "K0III"),
    (18, "Fomalhaut",   344.4127, -29.6221,  1.16, "A3V"),
    (19, "Deneb",       310.3580,  45.2803,  1.25, "A2Ia"),
    (20, "Mimosa",      191.9303, -59.6888,  1.25, "B0.5III"),
]

# ── DB ────────────────────────────────────────────────────────────────────────
def get_db():
    conn = sqlite3.connect(DB)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    conn = get_db()
    conn.executescript("""
    CREATE TABLE IF NOT EXISTS catalog_stars (
        id      INTEGER PRIMARY KEY,
        name    TEXT    NOT NULL,
        ra      REAL    NOT NULL,
        dec     REAL    NOT NULL,
        mag_v   REAL,
        sptype  TEXT
    );
    CREATE TABLE IF NOT EXISTS tap_schema_schemas (
        schema_name  TEXT NOT NULL,
        utype        TEXT,
        description  TEXT,
        schema_index INTEGER
    );
    CREATE TABLE IF NOT EXISTS tap_schema_tables (
        schema_name TEXT NOT NULL,
        table_name  TEXT NOT NULL,
        table_type  TEXT NOT NULL,
        utype       TEXT,
        description TEXT,
        table_index INTEGER
    );
    CREATE TABLE IF NOT EXISTS tap_schema_columns (
        table_name   TEXT    NOT NULL,
        column_name  TEXT    NOT NULL,
        datatype     TEXT    NOT NULL,
        arraysize    TEXT,
        xtype        TEXT,
        "size"       INTEGER,
        description  TEXT,
        utype        TEXT,
        unit         TEXT,
        ucd          TEXT,
        indexed      INTEGER NOT NULL DEFAULT 0,
        principal    INTEGER NOT NULL DEFAULT 0,
        std          INTEGER NOT NULL DEFAULT 0,
        column_index INTEGER
    );
    CREATE TABLE IF NOT EXISTS tap_schema_keys (
        key_id       TEXT NOT NULL,
        from_table   TEXT NOT NULL,
        target_table TEXT NOT NULL,
        description  TEXT,
        utype        TEXT
    );
    CREATE TABLE IF NOT EXISTS tap_schema_key_columns (
        key_id        TEXT NOT NULL,
        from_column   TEXT NOT NULL,
        target_column TEXT NOT NULL
    );
    """)

    c = conn.cursor()

    if not c.execute("SELECT 1 FROM catalog_stars LIMIT 1").fetchone():
        c.executemany("INSERT INTO catalog_stars VALUES (?,?,?,?,?,?)", STARS)

    if not c.execute("SELECT 1 FROM tap_schema_schemas LIMIT 1").fetchone():
        c.executemany("INSERT INTO tap_schema_schemas VALUES (?,?,?,?)", [
            ("TAP_SCHEMA", None, "TAP metadata schema", 0),
            ("catalog",    None, "Sample bright-star catalog", 1),
        ])
        c.executemany("INSERT INTO tap_schema_tables VALUES (?,?,?,?,?,?)", [
            ("TAP_SCHEMA", "TAP_SCHEMA.schemas",     "table", None, "Schema metadata",        0),
            ("TAP_SCHEMA", "TAP_SCHEMA.tables",      "table", None, "Table metadata",         1),
            ("TAP_SCHEMA", "TAP_SCHEMA.columns",     "table", None, "Column metadata",        2),
            ("TAP_SCHEMA", "TAP_SCHEMA.keys",        "table", None, "Foreign key metadata",   3),
            ("TAP_SCHEMA", "TAP_SCHEMA.key_columns", "table", None, "FK column pairs",        4),
            ("catalog",    "catalog.stars",          "table", None, "20 brightest stars",     0),
        ])
        c.executemany(
            "INSERT INTO tap_schema_columns VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [
                # catalog.stars
                ("catalog.stars","id",     "int",    None, None, None, "Row ID",       None, None,  "meta.id",                 1,1,0,0),
                ("catalog.stars","name",   "char",   "*",  None, None, "Star name",    None, None,  "meta.id;src",             0,1,0,1),
                ("catalog.stars","ra",     "double", None, None, None, "RA J2000",     None, "deg", "pos.eq.ra;meta.main",     1,1,0,2),
                ("catalog.stars","dec",    "double", None, None, None, "Dec J2000",    None, "deg", "pos.eq.dec;meta.main",    1,1,0,3),
                ("catalog.stars","mag_v",  "float",  None, None, None, "V magnitude",  None, "mag", "phot.mag;em.opt.V",       1,1,0,4),
                ("catalog.stars","sptype", "char",   "*",  None, None, "Spectral type",None, None,  "src.spType",              0,1,0,5),
                # TAP_SCHEMA.schemas
                ("TAP_SCHEMA.schemas","schema_name", "char","*",None,None,"Schema name", None,None,"meta.id;meta.table",0,1,1,0),
                ("TAP_SCHEMA.schemas","utype",       "char","*",None,None,"Utype",       None,None,None,                0,0,1,1),
                ("TAP_SCHEMA.schemas","description", "char","*",None,None,"Description", None,None,"meta.note",         0,0,1,2),
                ("TAP_SCHEMA.schemas","schema_index","int", None,None,None,"Order index",None,None,None,                0,0,1,3),
                # TAP_SCHEMA.tables
                ("TAP_SCHEMA.tables","schema_name","char","*",None,None,"Schema name",None,None,"meta.id;meta.table",0,1,1,0),
                ("TAP_SCHEMA.tables","table_name", "char","*",None,None,"Table name", None,None,"meta.id;meta.table",1,1,1,1),
                ("TAP_SCHEMA.tables","table_type", "char","*",None,None,"table/view", None,None,None,                0,1,1,2),
                ("TAP_SCHEMA.tables","description","char","*",None,None,"Description",None,None,"meta.note",         0,0,1,3),
                ("TAP_SCHEMA.tables","table_index","int", None,None,None,"Order index",None,None,None,               0,0,1,4),
                # TAP_SCHEMA.columns (subset)
                ("TAP_SCHEMA.columns","table_name",  "char","*",None,None,"Table name",  None,None,"meta.id;meta.table",0,1,1,0),
                ("TAP_SCHEMA.columns","column_name", "char","*",None,None,"Column name", None,None,"meta.id;meta.table",0,1,1,1),
                ("TAP_SCHEMA.columns","datatype",    "char","*",None,None,"VOTable type",None,None,None,               0,1,1,2),
                ("TAP_SCHEMA.columns","description", "char","*",None,None,"Description", None,None,"meta.note",        0,0,1,3),
                ("TAP_SCHEMA.columns","ucd",         "char","*",None,None,"UCD",         None,None,None,               0,0,1,4),
                ("TAP_SCHEMA.columns","unit",        "char","*",None,None,"Unit",        None,None,"meta.unit",        0,0,1,5),
                ("TAP_SCHEMA.columns","indexed",     "int", None,None,None,"1=indexed",  None,None,None,               0,1,1,6),
                ("TAP_SCHEMA.columns","principal",   "int", None,None,None,"1=principal",None,None,None,               0,1,1,7),
                ("TAP_SCHEMA.columns","std",         "int", None,None,None,"1=standard", None,None,None,               0,1,1,8),
            ]
        )

    conn.commit()
    conn.close()

# ── ADQL → SQLite ─────────────────────────────────────────────────────────────
TABLE_MAP = [
    (r"TAP_SCHEMA\.schemas",     "tap_schema_schemas"),
    (r"TAP_SCHEMA\.tables",      "tap_schema_tables"),
    (r"TAP_SCHEMA\.columns",     "tap_schema_columns"),
    (r"TAP_SCHEMA\.keys",        "tap_schema_keys"),
    (r"TAP_SCHEMA\.key_columns", "tap_schema_key_columns"),
    (r"catalog\.stars",          "catalog_stars"),
]

def adql_to_sqlite(adql):
    sql = adql.strip().rstrip(";")
    # capture TOP N
    m = re.search(r"\bSELECT\s+TOP\s+(\d+)\b", sql, re.IGNORECASE)
    top_n = int(m.group(1)) if m else None
    sql = re.sub(r"\bTOP\s+\d+\b\s*", "", sql, flags=re.IGNORECASE)
    # remap schema-qualified names
    for pattern, replacement in TABLE_MAP:
        sql = re.sub(r"\b" + pattern + r"\b", replacement, sql, flags=re.IGNORECASE)
    if top_n is not None and "LIMIT" not in sql.upper():
        sql += f" LIMIT {top_n}"
    return sql.strip()

# ── VOTable ───────────────────────────────────────────────────────────────────
_VOTYPE = {
    "int": "int", "integer": "int", "bigint": "long",
    "float": "float", "double": "double", "real": "float",
    "char": "char", "text": "char", "varchar": "char",
    "boolean": "boolean",
}

def _guess_type(val):
    if isinstance(val, float): return "double"
    if isinstance(val, int):   return "int"
    return "char"

def rows_to_votable(col_names, rows, overflow=False):
    # infer VOTable types from first non-null value per column
    vtypes = ["char"] * len(col_names)
    for row in rows:
        for i, v in enumerate(row):
            if v is not None:
                vtypes[i] = _guess_type(v)
        if all(t != "char" for t in vtypes):
            break

    lines = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<VOTABLE version="1.4" xmlns="http://www.ivoa.net/xml/VOTable/v1.4">',
        ' <RESOURCE type="results">',
        f'  <INFO name="QUERY_STATUS" value="{"OVERFLOW" if overflow else "OK"}"/>',
        '  <TABLE>',
    ]
    for name, vt in zip(col_names, vtypes):
        asize = ' arraysize="*"' if vt == "char" else ""
        lines.append(f'   <FIELD name="{name}" datatype="{vt}"{asize}/>')
    lines += ["   <DATA>", "    <TABLEDATA>"]
    for row in rows:
        cells = "".join(
            f"<TD>{'' if v is None else str(v)}</TD>" for v in row
        )
        lines.append(f"     <TR>{cells}</TR>")
    lines += ["    </TABLEDATA>", "   </DATA>", "  </TABLE>",
              " </RESOURCE>", "</VOTABLE>"]
    return "\n".join(lines)

def error_votable(msg):
    safe = msg.replace("&","&amp;").replace("<","&lt;").replace(">","&gt;")
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<VOTABLE version="1.4" xmlns="http://www.ivoa.net/xml/VOTable/v1.4">\n'
        ' <RESOURCE type="results">\n'
        f'  <INFO name="QUERY_STATUS" value="ERROR">{safe}</INFO>\n'
        ' </RESOURCE>\n</VOTABLE>'
    )

# ── query execution ───────────────────────────────────────────────────────────
def run_query(lang, query, maxrec=None):
    if lang.upper() not in ("ADQL", "ADQL-2.0"):
        raise ValueError(f"Unsupported LANG: {lang}")
    sql = adql_to_sqlite(query)
    if maxrec is not None and "LIMIT" not in sql.upper():
        sql += f" LIMIT {maxrec}"
    conn = get_db()
    try:
        cur  = conn.execute(sql)
        cols = [d[0] for d in cur.description]
        rows = [list(r) for r in cur.fetchall()]
        return cols, rows
    finally:
        conn.close()

# ── /sync ─────────────────────────────────────────────────────────────────────
@app.route(BASE + "/sync", methods=["GET", "POST"])
@app.route("/sync", methods=["GET", "POST"])
def sync():
    p      = request.form if request.method == "POST" else request.args
    req    = p.get("REQUEST", p.get("request", "doQuery"))
    if req.lower() not in ("doquery",):
        return Response(
            error_votable(f"Unsupported REQUEST value: {req}"),
            mimetype="application/x-votable+xml", status=400
        )
    lang   = p.get("LANG",   p.get("lang",   ""))
    query  = p.get("QUERY",  p.get("query",  ""))
    maxrec = p.get("MAXREC", p.get("maxrec", None))
    if maxrec:
        try:    maxrec = int(maxrec)
        except: maxrec = None
    if not lang or not query:
        return Response(
            error_votable("LANG and QUERY parameters required"),
            mimetype="application/x-votable+xml", status=400
        )
    try:
        cols, rows = run_query(lang, query, maxrec)
        return Response(rows_to_votable(cols, rows), mimetype="application/x-votable+xml")
    except Exception as e:
        return Response(error_votable(str(e)), mimetype="application/x-votable+xml", status=400)

# ── /async ────────────────────────────────────────────────────────────────────
def _run_job(job_id):
    with JOBS_LOCK:
        job = JOBS[job_id]
        job["phase"] = "EXECUTING"
    try:
        cols, rows = run_query(job["lang"], job["query"], job.get("maxrec"))
        xml = rows_to_votable(cols, rows)
        with JOBS_LOCK:
            JOBS[job_id].update(phase="COMPLETED", result=xml)
    except Exception as e:
        with JOBS_LOCK:
            JOBS[job_id].update(phase="ERROR", error=str(e))

def _job_xml(job_id, job, host=None):
    base_url = f"http://{host or f'localhost:{PORT}'}{BASE}"
    result_href = f"{base_url}/async/{job_id}/results/result"
    return (
        '<?xml version="1.0"?>\n'
        '<job xmlns="http://www.ivoa.net/xml/UWS/v1.0"'
        ' xmlns:xlink="http://www.w3.org/1999/xlink">\n'
        f' <jobId>{job_id}</jobId>\n'
        f' <phase>{job["phase"]}</phase>\n'
        f' <results>\n'
        f'  <result id="result" xlink:href="{result_href}"/>\n'
        f' </results>\n'
        '</job>'
    )

@app.route(BASE + "/async", methods=["GET", "POST"])
@app.route("/async", methods=["GET", "POST"])
def async_list():
    if request.method == "GET":
        with JOBS_LOCK:
            items = "".join(
                f'<jobref id="{jid}"><phase>{j["phase"]}</phase></jobref>'
                for jid, j in JOBS.items()
            )
        return Response(
            f'<?xml version="1.0"?><jobs xmlns="http://www.ivoa.net/xml/UWS/v1.0">{items}</jobs>',
            mimetype="application/xml"
        )
    p       = request.form
    lang    = p.get("LANG",   p.get("lang",   "ADQL"))
    query   = p.get("QUERY",  p.get("query",  ""))
    maxrec  = p.get("MAXREC", p.get("maxrec", None))
    phase_r = p.get("PHASE",  p.get("phase",  "RUN"))  # auto-execute unless client sends PHASE=PENDING
    job_id  = str(uuid.uuid4())[:8]
    with JOBS_LOCK:
        JOBS[job_id] = dict(
            phase="PENDING", lang=lang, query=query,
            maxrec=int(maxrec) if maxrec else None,
            result=None, error=None
        )
    if phase_r.upper() == "RUN":
        with JOBS_LOCK:
            JOBS[job_id]["phase"] = "QUEUED"
        threading.Thread(target=_run_job, args=(job_id,), daemon=True).start()
    return redirect(f"http://{request.host}{BASE}/async/{job_id}", code=303)

@app.route(BASE + "/async/<job_id>", methods=["GET"])
@app.route("/async/<job_id>", methods=["GET"])
def async_job(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return Response("Job not found", status=404)
    return Response(_job_xml(job_id, job, request.host), mimetype="application/xml")

@app.route(BASE + "/async/<job_id>/phase", methods=["GET", "POST"])
@app.route("/async/<job_id>/phase", methods=["GET", "POST"])
def async_phase(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return Response("Job not found", status=404)
    if request.method == "POST":
        ph = request.form.get("PHASE", request.form.get("phase", ""))
        if ph.upper() == "RUN" and job["phase"] in ("PENDING", "HELD"):
            with JOBS_LOCK:
                JOBS[job_id]["phase"] = "QUEUED"
            threading.Thread(target=_run_job, args=(job_id,), daemon=True).start()
        return redirect(f"http://{request.host}{BASE}/async/{job_id}", code=303)
    return Response(job["phase"], mimetype="text/plain")

@app.route(BASE + "/async/<job_id>/results/result")
@app.route("/async/<job_id>/results/result")
def async_result(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return Response("Job not found", status=404)
    if job["phase"] != "COMPLETED":
        return redirect(f"{BASE}/async/{job_id}", code=303)
    return Response(job["result"], mimetype="application/x-votable+xml")

@app.route(BASE + "/async/<job_id>/error")
@app.route("/async/<job_id>/error")
def async_error(job_id):
    with JOBS_LOCK:
        job = JOBS.get(job_id)
    if not job:
        return Response("Job not found", status=404)
    return Response(
        error_votable(job.get("error") or "No error recorded"),
        mimetype="application/x-votable+xml"
    )

# ── /capabilities ─────────────────────────────────────────────────────────────
@app.route(BASE + "/capabilities")
@app.route("/capabilities")
def capabilities():
    b = f"http://{request.host}{BASE}"
    xml = f"""<?xml version="1.0" encoding="UTF-8"?>
<capabilities xmlns:vr="http://www.ivoa.net/xml/VOResource/v1.0"
              xmlns:vs="http://www.ivoa.net/xml/VODataService/v1.1"
              xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">
  <capability standardID="ivo://ivoa.net/std/TAP">
    <interface xsi:type="vs:ParamHTTP" version="1.1">
      <accessURL use="base">{b}</accessURL>
    </interface>
  </capability>
  <capability standardID="ivo://ivoa.net/std/VOSI#availability">
    <interface xsi:type="vs:ParamHTTP">
      <accessURL use="full">{b}/availability</accessURL>
    </interface>
  </capability>
  <capability standardID="ivo://ivoa.net/std/VOSI#capabilities">
    <interface xsi:type="vs:ParamHTTP">
      <accessURL use="full">{b}/capabilities</accessURL>
    </interface>
  </capability>
  <capability standardID="ivo://ivoa.net/std/VOSI#tables">
    <interface xsi:type="vs:ParamHTTP">
      <accessURL use="full">{b}/tables</accessURL>
    </interface>
  </capability>
</capabilities>"""
    return Response(xml, mimetype="application/xml")

# ── /availability ─────────────────────────────────────────────────────────────
@app.route(BASE + "/availability")
@app.route("/availability")
def availability():
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<availability xmlns="http://www.ivoa.net/xml/VOSIAvailability/v1.0">\n'
        '  <available>true</available>\n'
        '  <note>Minimal TAP 1.1 — operational</note>\n'
        '</availability>'
    )
    return Response(xml, mimetype="application/xml")

# ── /tables (VOSI) ────────────────────────────────────────────────────────────
@app.route(BASE + "/tables")
@app.route("/tables")
def vosi_tables():
    conn    = get_db()
    schemas = conn.execute("SELECT * FROM tap_schema_schemas ORDER BY schema_index").fetchall()
    tables  = conn.execute("SELECT * FROM tap_schema_tables  ORDER BY schema_name, table_index").fetchall()
    columns = conn.execute("SELECT * FROM tap_schema_columns ORDER BY table_name, column_index").fetchall()
    conn.close()

    cols_by_table   = defaultdict(list)
    for col in columns:
        cols_by_table[col["table_name"]].append(col)
    tables_by_schema = defaultdict(list)
    for t in tables:
        tables_by_schema[t["schema_name"]].append(t)

    def esc(s): return (s or "").replace("&","&amp;").replace("<","&lt;")

    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        '<tableset xmlns="http://www.ivoa.net/xml/VOSITables/v1.0"'
        ' xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"'
        ' xmlns:vs="http://www.ivoa.net/xml/VODataService/v1.1">',
    ]
    for s in schemas:
        sname = s["schema_name"]
        out += [f'  <schema>', f'    <name>{esc(sname)}</name>']
        if s["description"]:
            out.append(f'    <description>{esc(s["description"])}</description>')
        for t in tables_by_schema.get(sname, []):
            tname = t["table_name"]
            out += [f'    <table type="{t["table_type"]}">',
                    f'      <name>{esc(tname)}</name>']
            if t["description"]:
                out.append(f'      <description>{esc(t["description"])}</description>')
            for col in cols_by_table.get(tname, []):
                asize = f' arraysize="{col["arraysize"]}"' if col["arraysize"] else ""
                out += [
                    '      <column>',
                    f'        <name>{esc(col["column_name"])}</name>',
                ]
                if col["description"]:
                    out.append(f'        <description>{esc(col["description"])}</description>')
                if col["ucd"]:
                    out.append(f'        <ucd>{esc(col["ucd"])}</ucd>')
                if col["unit"]:
                    out.append(f'        <unit>{esc(col["unit"])}</unit>')
                out += [
                    f'        <dataType xsi:type="vs:VOTableType"{asize}>{col["datatype"]}</dataType>',
                    '      </column>',
                ]
            out += ['    </table>']
        out += ['  </schema>']
    out.append('</tableset>')
    return Response("\n".join(out), mimetype="application/xml")

# ── root ──────────────────────────────────────────────────────────────────────
@app.route(BASE)
@app.route(BASE + "/")
def root():
    return """<html><body>
<h1>Minimal TAP 1.1 Service</h1>
<p>Backend: SQLite &nbsp;|&nbsp; Catalog: <code>catalog.stars</code> (20 bright stars)</p>
<h2>Endpoints</h2>
<ul>
  <li><a href="/tap/sync">/tap/sync</a></li>
  <li><a href="/tap/async">/tap/async</a></li>
  <li><a href="/tap/capabilities">/tap/capabilities</a></li>
  <li><a href="/tap/availability">/tap/availability</a></li>
  <li><a href="/tap/tables">/tap/tables</a></li>
</ul>
<h2>Quick test</h2>
<pre>curl http://localhost:8080/tap/sync \\
  -d "LANG=ADQL&amp;QUERY=SELECT TOP 5 name,ra,dec,mag_v FROM catalog.stars ORDER BY mag_v"</pre>
<pre>curl http://localhost:8080/tap/sync \\
  -d "LANG=ADQL&amp;QUERY=SELECT * FROM TAP_SCHEMA.tables"</pre>
</body></html>"""

# ── main ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    init_db()
    print(f"TAP service → http://localhost:{PORT}{BASE}")
    app.run(host="0.0.0.0", port=PORT, debug=False)
