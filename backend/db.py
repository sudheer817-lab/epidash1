from __future__ import annotations
import sqlite3
from contextlib import contextmanager
from .config import DB_PATH, DATA_DIR

SCHEMA = """
CREATE TABLE IF NOT EXISTS users(username TEXT PRIMARY KEY, display_name TEXT, role TEXT, scope_json TEXT,
    active INTEGER DEFAULT 1, password_hash TEXT, salt TEXT);
CREATE TABLE IF NOT EXISTS geographies(geography_code TEXT PRIMARY KEY, name TEXT, lat REAL, lon REAL, boundary_version TEXT);
CREATE TABLE IF NOT EXISTS diseases(disease_code TEXT PRIMARY KEY, name TEXT, case_definition_version TEXT, has_tests INTEGER);
CREATE TABLE IF NOT EXISTS snapshots(snapshot_id TEXT PRIMARY KEY, dataset_id TEXT, created_at TEXT, source_as_of TEXT,
    revision_number INTEGER, status TEXT, row_count INTEGER, note TEXT, created_by TEXT);
CREATE TABLE IF NOT EXISTS observations(snapshot_id TEXT, tenant_id TEXT, dataset_id TEXT, source_id TEXT, source_record_id TEXT,
    disease_code TEXT, geography_code TEXT, geography_boundary_version TEXT, period_start TEXT, period_end TEXT,
    reporting_calendar TEXT, date_basis TEXT, case_definition_version TEXT, stratum TEXT, aggregation_level TEXT,
    new_cases INTEGER, tests INTEGER, positive_tests INTEGER, deaths INTEGER, admissions INTEGER,
    population INTEGER, population_reference_year INTEGER, population_source TEXT,
    expected_facilities INTEGER, reporting_facilities INTEGER,
    received_at TEXT, source_as_of TEXT, revision_number INTEGER, schema_version TEXT, quality_flags TEXT);
CREATE INDEX IF NOT EXISTS ix_obs ON observations(snapshot_id, disease_code, geography_code);
CREATE TABLE IF NOT EXISTS imports(job_id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE, filename TEXT, status TEXT,
    created_by TEXT, created_at TEXT, summary_json TEXT, snapshot_id TEXT);
CREATE TABLE IF NOT EXISTS import_rows(job_id TEXT, row_num INTEGER, status TEXT, reason TEXT, payload_json TEXT);
CREATE INDEX IF NOT EXISTS ix_import_rows ON import_rows(job_id, status);
CREATE TABLE IF NOT EXISTS rules(rule_id TEXT, version INTEGER, name TEXT, disease_code TEXT, geography_code TEXT, metric TEXT,
    window_weeks INTEGER, comparator TEXT, threshold REAL, min_cases INTEGER, severity TEXT, cooldown_weeks INTEGER,
    owner TEXT, active INTEGER, created_by TEXT, created_at TEXT, PRIMARY KEY(rule_id, version));
CREATE TABLE IF NOT EXISTS signals(signal_id INTEGER PRIMARY KEY AUTOINCREMENT, dedupe_key TEXT UNIQUE, rule_id TEXT, rule_version INTEGER,
    rule_name TEXT, disease_code TEXT, geography_code TEXT, window_start TEXT, window_end TEXT, severity TEXT, status TEXT,
    owner TEXT, due_at TEXT, value REAL, threshold REAL, detail_json TEXT, snapshot_id TEXT, version INTEGER DEFAULT 1,
    created_at TEXT, updated_at TEXT, closed_reason TEXT);
CREATE TABLE IF NOT EXISTS signal_actions(id INTEGER PRIMARY KEY AUTOINCREMENT, signal_id INTEGER, ts TEXT, username TEXT, action TEXT, note TEXT);
CREATE TABLE IF NOT EXISTS forecast_runs(run_id TEXT PRIMARY KEY, status TEXT, disease_code TEXT, geography_code TEXT, horizon INTEGER,
    snapshot_id TEXT, scope_key TEXT, result_json TEXT, created_by TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS reports(report_id TEXT PRIMARY KEY, title TEXT, created_by TEXT, created_at TEXT, scope_key TEXT);
CREATE TABLE IF NOT EXISTS report_versions(report_id TEXT, version INTEGER, status TEXT, snapshot_id TEXT, content_json TEXT,
    author TEXT, reviewer TEXT, updated_at TEXT, PRIMARY KEY(report_id, version));
CREATE TABLE IF NOT EXISTS evidence(evidence_id TEXT PRIMARY KEY, ts TEXT, username TEXT, scope_key TEXT, question TEXT,
    snapshot_id TEXT, record_json TEXT);
CREATE TABLE IF NOT EXISTS saved_views(id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT, name TEXT, view_json TEXT, created_at TEXT);
CREATE TABLE IF NOT EXISTS audit(id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, username TEXT, role TEXT, action TEXT,
    resource TEXT, detail TEXT, correlation_id TEXT);
"""


def connect() -> sqlite3.Connection:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(DB_PATH, timeout=30, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


@contextmanager
def tx():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def fetch_all(sql: str, params=()) -> list[dict]:
    with tx() as c:
        return [dict(r) for r in c.execute(sql, params).fetchall()]


def fetch_one(sql: str, params=()) -> dict | None:
    rows = fetch_all(sql, params)
    return rows[0] if rows else None


def execute(sql: str, params=()) -> int:
    with tx() as c:
        return c.execute(sql, params).lastrowid


def init_db() -> None:
    with tx() as c:
        c.executescript(SCHEMA)
