"""SQLite job store for forge-fleet MVP."""

from __future__ import annotations

import json
import os
import secrets
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

from fleet_server import telemetry_periods, telemetry_rollup, versioning

_lock = threading.Lock()


def _ensure_telemetry_table(conn: sqlite3.Connection) -> None:
    """Idempotent: ``telemetry_samples`` + index (also created by schema v3 migration)."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS telemetry_samples (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            payload_json TEXT NOT NULL
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_telemetry_samples_ts ON telemetry_samples (ts)")


def _ensure_energy_ledger(conn: sqlite3.Connection) -> None:
    """Single-row cumulative energy (Wh) from RAPL counters + NVIDIA power × time."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS fleet_energy_ledger (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            cumulative_wh_rapl REAL NOT NULL DEFAULT 0,
            cumulative_wh_gpu REAL NOT NULL DEFAULT 0,
            updated REAL NOT NULL DEFAULT 0,
            last_ts REAL,
            last_rapl_uj REAL,
            last_gpu_power_w REAL
        )
        """
    )
    row = conn.execute("SELECT id FROM fleet_energy_ledger WHERE id = 1").fetchone()
    if row is None:
        conn.execute(
            """
            INSERT INTO fleet_energy_ledger
                (id, cumulative_wh_rapl, cumulative_wh_gpu, updated, last_ts, last_rapl_uj, last_gpu_power_w)
            VALUES (1, 0, 0, 0, NULL, NULL, NULL)
            """
        )


def _ensure_rollup_minmax_columns(conn: sqlite3.Connection) -> None:
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(telemetry_buckets_5m)").fetchall()}
    for name, typ in (
        ("cpu_min", "REAL"),
        ("cpu_max", "REAL"),
        ("mem_min", "REAL"),
        ("mem_max", "REAL"),
        ("load_pct_min", "REAL"),
        ("load_pct_max", "REAL"),
    ):
        if name not in cols:
            conn.execute(f"ALTER TABLE telemetry_buckets_5m ADD COLUMN {name} {typ}")


def _ensure_environment_versions_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS environment_versions (
            id TEXT PRIMARY KEY,
            environment_id TEXT NOT NULL,
            created_at REAL NOT NULL,
            image_digest TEXT,
            schema_head TEXT,
            git_ref TEXT,
            job_id TEXT,
            backup_job_id TEXT,
            status TEXT NOT NULL DEFAULT 'active'
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_environment_versions_env ON environment_versions (environment_id, created_at DESC)"
    )


def _ensure_cooldown_table(conn: sqlite3.Connection) -> None:
    """LLM thermal guard (and similar) report wall-clock delay intervals here."""
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS fleet_cooldown_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            ts REAL NOT NULL,
            duration_s REAL NOT NULL,
            kind TEXT,
            meta_json TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_fleet_cooldown_ts ON fleet_cooldown_events (ts)")


def connect(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), check_same_thread=False, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout = 30000")
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jobs (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            argv_json TEXT NOT NULL,
            session_id TEXT,
            meta_json TEXT,
            stdout TEXT,
            stderr TEXT,
            exit_code INTEGER,
            container_id TEXT,
            created REAL NOT NULL,
            updated REAL NOT NULL
        )
        """
    )
    _migrate_jobs_schema(conn)
    _migrate_fleet_schema_table(conn)
    _sync_fleet_version_row(conn)
    _ensure_telemetry_table(conn)
    _ensure_energy_ledger(conn)
    _ensure_cooldown_table(conn)
    _ensure_migration_tables(conn)
    telemetry_rollup.ensure_rollup_tables(conn)
    try:
        from fleet_server.db_audit.persist import ensure_tables as ensure_db_audit_tables

        ensure_db_audit_tables(conn)
    except Exception:
        pass
    try:
        from fleet_server import security_store

        security_store.ensure_security_tables(conn)
    except Exception:
        pass
    conn.commit()
    return conn


def _migrate_jobs_schema(conn: sqlite3.Connection) -> None:
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    if "running_started" not in cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN running_started REAL")


def _migrate_fleet_schema_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS fleet_schema (
            id INTEGER PRIMARY KEY CHECK (id = 1),
            package_semver TEXT NOT NULL,
            db_schema_version INTEGER NOT NULL,
            updated REAL NOT NULL
        )
        """
    )


def _sync_fleet_version_row(conn: sqlite3.Connection) -> None:
    """Persist package semver + DB schema revision (schema bumps with migrations in this module)."""
    now = time.time()
    sem = versioning.package_semver()
    code_schema = int(versioning.FLEET_DB_SCHEMA_VERSION)
    row = conn.execute("SELECT package_semver, db_schema_version FROM fleet_schema WHERE id = 1").fetchone()
    if row is None:
        conn.execute(
            "INSERT INTO fleet_schema (id, package_semver, db_schema_version, updated) VALUES (1, ?, ?, ?)",
            (sem, 1, now),
        )
        stored_schema = 1
    else:
        stored_schema = int(row["db_schema_version"] or 1)
    new_schema = stored_schema
    if code_schema > stored_schema:
        _run_fleet_schema_migrations(conn, stored_schema, code_schema)
        new_schema = code_schema
    elif code_schema < stored_schema:
        # Database was upgraded by a newer Fleet binary — do not downgrade schema from older code.
        new_schema = stored_schema
    conn.execute(
        "UPDATE fleet_schema SET package_semver = ?, db_schema_version = ?, updated = ? WHERE id = 1",
        (sem, new_schema, now),
    )


def _run_fleet_schema_migrations(conn: sqlite3.Connection, from_v: int, to_v: int) -> None:
    """Apply incremental SQLite migrations when ``versioning.FLEET_DB_SCHEMA_VERSION`` increases."""
    v = int(from_v)
    target = int(to_v)
    while v < target:
        next_v = v + 1
        if next_v == 2:
            # v2 introduces ``fleet_schema`` itself — nothing to ALTER on jobs; table already created.
            pass
        # elif next_v == 3: ...
        elif next_v == 3:
            _ensure_telemetry_table(conn)
        elif next_v == 4:
            _ensure_energy_ledger(conn)
        elif next_v == 5:
            _ensure_cooldown_table(conn)
        elif next_v == 6:
            _ensure_job_worker_bridge_columns(conn)
        elif next_v == 7:
            _ensure_migration_tables(conn)
        elif next_v == 8:
            telemetry_rollup.ensure_rollup_tables(conn)
        elif next_v == 9:
            _ensure_environment_versions_table(conn)
        elif next_v == 10:
            from fleet_server import security_store

            security_store.ensure_security_tables(conn)
            _ensure_rollup_minmax_columns(conn)
            sess_cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(fleet_auth_sessions)").fetchall()}
            if sess_cols and "session_secret" not in sess_cols:
                conn.execute(
                    "ALTER TABLE fleet_auth_sessions ADD COLUMN session_secret TEXT NOT NULL DEFAULT ''"
                )
        elif next_v == 11:
            from fleet_server import presence

            presence.ensure_table(conn)
        elif next_v == 12:
            from fleet_server.db_audit.persist import ensure_tables

            ensure_tables(conn)
        else:
            raise RuntimeError(f"fleet_schema migration missing for {v} -> {next_v}")
        v = next_v


def get_fleet_version_row(conn: sqlite3.Connection) -> dict[str, Any]:
    row = conn.execute(
        "SELECT package_semver, db_schema_version, updated FROM fleet_schema WHERE id = 1"
    ).fetchone()
    if row is None:
        return {
            "package_semver": versioning.package_semver(),
            "db_schema_version": int(versioning.FLEET_DB_SCHEMA_VERSION),
            "updated": None,
        }
    return {
        "package_semver": str(row["package_semver"] or ""),
        "db_schema_version": int(row["db_schema_version"] or 1),
        "updated": float(row["updated"]) if row["updated"] is not None else None,
    }


def insert_job(
    conn: sqlite3.Connection,
    *,
    kind: str,
    argv: list[str],
    session_id: str,
    meta: dict[str, Any],
    job_id: str | None = None,
) -> str:
    jid = str(job_id or "").strip() or uuid.uuid4().hex
    now = time.time()
    with _lock:
        conn.execute(
            """
            INSERT INTO jobs (id, kind, status, argv_json, session_id, meta_json, stdout, stderr, exit_code, container_id, created, updated)
            VALUES (?, ?, 'queued', ?, ?, ?, '', '', NULL, NULL, ?, ?)
            """,
            (
                jid,
                kind,
                json.dumps(argv),
                session_id,
                json.dumps(meta),
                now,
                now,
            ),
        )
        conn.commit()
    return jid


def update_job(
    conn: sqlite3.Connection,
    jid: str,
    *,
    status: str | None = None,
    stdout: str | None = None,
    stderr: str | None = None,
    exit_code: int | None = None,
    container_id: str | None = None,
    running_started: float | None = None,
) -> None:
    now = time.time()
    fields: list[str] = ["updated = ?"]
    vals: list[Any] = [now]
    if status is not None:
        fields.append("status = ?")
        vals.append(status)
    if stdout is not None:
        fields.append("stdout = ?")
        vals.append(stdout[:1_000_000])
    if stderr is not None:
        fields.append("stderr = ?")
        vals.append(stderr[:256_000])
    if exit_code is not None:
        fields.append("exit_code = ?")
        vals.append(exit_code)
    if container_id is not None:
        fields.append("container_id = ?")
        vals.append(container_id)
    if running_started is not None:
        fields.append("running_started = ?")
        vals.append(running_started)
    vals.append(jid)
    with _lock:
        conn.execute(f"UPDATE jobs SET {', '.join(fields)} WHERE id = ?", vals)
        conn.commit()
    if status is not None:
        try:
            from fleet_server import presence

            presence.sync_job_presence(conn, jid)
        except Exception:
            pass


def _safe_json_dict(raw: Any) -> dict[str, Any] | None:
    if raw is None or raw == "":
        return None
    try:
        o = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, json.JSONDecodeError):
        return None
    return o if isinstance(o, dict) else None


def _ensure_job_worker_bridge_columns(conn: sqlite3.Connection) -> None:
    cols = {str(r[1]) for r in conn.execute("PRAGMA table_info(jobs)").fetchall()}
    if "worker_progress_json" not in cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN worker_progress_json TEXT")
    if "worker_result_json" not in cols:
        conn.execute("ALTER TABLE jobs ADD COLUMN worker_result_json TEXT")


def get_job(conn: sqlite3.Connection, jid: str) -> dict[str, Any] | None:
    cur = conn.execute("SELECT * FROM jobs WHERE id = ?", (jid,))
    row = cur.fetchone()
    if row is None:
        return None
    d = dict(row)
    d["argv"] = json.loads(d.pop("argv_json") or "[]")
    d["meta"] = json.loads(d.pop("meta_json") or "{}")
    wp_raw = d.pop("worker_progress_json", None)
    wr_raw = d.pop("worker_result_json", None)
    d["worker_progress"] = _safe_json_dict(wp_raw)
    d["worker_result"] = _safe_json_dict(wr_raw)
    return d


def authenticate_workspace_worker_bridge(
    conn: sqlite3.Connection, jid: str, token: str
) -> tuple[dict[str, Any] | None, str | None]:
    """
    Validate ``X-Workspace-Worker-Token`` against ``meta.workspace_worker_token``.
    Returns ``(job_row, None)`` or ``(None, error_tag)``.
    """
    row = get_job(conn, jid)
    if row is None:
        return None, "not_found"
    meta = row.get("meta") if isinstance(row.get("meta"), dict) else {}
    exp = str(meta.get("workspace_worker_token") or "").strip()
    if not exp:
        return None, "forbidden"
    if not secrets.compare_digest(exp, (token or "").strip()):
        return None, "unauthorized"
    return row, None


def merge_job_meta(conn: sqlite3.Connection, jid: str, patch: dict[str, Any]) -> bool:
    """Merge ``patch`` into the job's ``meta_json``."""
    row = get_job(conn, jid)
    if row is None:
        return False
    meta = dict(row.get("meta") or {})
    meta.update(patch)
    now = time.time()
    with _lock:
        conn.execute(
            "UPDATE jobs SET meta_json = ?, updated = ? WHERE id = ?",
            (json.dumps(meta), now, jid),
        )
        conn.commit()
    return True


def merge_worker_progress(conn: sqlite3.Connection, jid: str, body: dict[str, Any]) -> None:
    row = get_job(conn, jid)
    if row is None:
        raise ValueError("not_found")
    cur = dict(row["worker_progress"]) if isinstance(row.get("worker_progress"), dict) else {}
    if "pct" in body and body["pct"] is not None:
        try:
            cur["pct"] = int(body["pct"])
        except (TypeError, ValueError):
            pass
    if body.get("phase_label") is not None:
        cur["phase_label"] = str(body["phase_label"])[:200]
    if body.get("phase") is not None:
        cur["phase"] = str(body["phase"])[:120]
    if body.get("status") is not None:
        cur["status"] = str(body["status"])[:80]
    if isinstance(body.get("phases"), list):
        cur["phases"] = body["phases"][:50]
    if body.get("message") is not None:
        cur["message"] = str(body["message"])[:8000]
    for key in ("epoch", "epochs"):
        if key in body and body[key] is not None:
            try:
                cur[key] = int(body[key])
            except (TypeError, ValueError):
                pass
    for key in ("loss", "loss_start"):
        if key in body and body[key] is not None:
            try:
                cur[key] = float(body[key])
            except (TypeError, ValueError):
                pass
    cur["updated"] = time.time()
    now = time.time()
    with _lock:
        conn.execute(
            "UPDATE jobs SET worker_progress_json = ?, updated = ? WHERE id = ?",
            (json.dumps(cur), now, jid),
        )
        conn.commit()


def set_worker_result(conn: sqlite3.Connection, jid: str, body: dict[str, Any]) -> None:
    now = time.time()
    blob = json.dumps(body)[:1_500_000]
    with _lock:
        conn.execute(
            "UPDATE jobs SET worker_result_json = ?, updated = ? WHERE id = ?",
            (blob, now, jid),
        )
        conn.commit()


def sum_accounted_core_seconds(conn: sqlite3.Connection) -> float:
    """Wall seconds jobs spent in ``running`` until a terminal status (1 logical core per job)."""
    cur = conn.execute(
        """
        SELECT COALESCE(SUM(
            CASE
                WHEN status IN ('completed', 'failed', 'cancelled')
                     AND running_started IS NOT NULL
                THEN MAX(0.0, updated - running_started)
                ELSE 0.0
            END
        ), 0.0) AS s
        FROM jobs
        """
    )
    row = cur.fetchone()
    if row is None:
        return 0.0
    return float(row["s"] or 0.0)


def count_jobs_by_status(conn: sqlite3.Connection) -> dict[str, int]:
    cur = conn.execute("SELECT status, COUNT(*) AS n FROM jobs GROUP BY status")
    return {str(r["status"]): int(r["n"]) for r in cur.fetchall()}


def count_running_jobs_by_container_class(conn: sqlite3.Connection) -> dict[str, int]:
    """Count ``running`` jobs by ``meta.container_class`` (missing → ``_none``)."""
    out: dict[str, int] = {}
    cur = conn.execute(
        "SELECT meta_json FROM jobs WHERE status = ?",
        ("running",),
    )
    for r in cur.fetchall():
        try:
            m = json.loads(r["meta_json"] or "{}")
        except json.JSONDecodeError:
            m = {}
        if not isinstance(m, dict):
            m = {}
        cc = str(m.get("container_class") or "").strip().lower()
        if not cc:
            cc = "_none"
        out[cc] = out.get(cc, 0) + 1
    return out


def workload_title_for_job(kind: str, session_id: str, meta: dict[str, Any]) -> str:
    """Short human label for admin tables (not a stable API contract)."""
    if not isinstance(meta, dict):
        meta = {}
    cc = str(meta.get("container_class") or "").strip().lower()
    sid = (session_id or "").strip()
    if cc == "host_cpu_probe":
        return "Test Fleet (host CPU probe)" if sid.startswith("test-fleet-") else "Host CPU probe"
    if cc == "empty":
        return "Empty container (internal)"
    if cc:
        return cc.replace("_", " ").strip().title()
    k = str(kind or "").strip().lower()
    if k == "docker_argv":
        return "Docker workload"
    return k or "Job"


def count_jobs(conn: sqlite3.Connection) -> int:
    row = conn.execute("SELECT COUNT(*) AS n FROM jobs").fetchone()
    if row is None:
        return 0
    return int(row["n"] or 0)


def find_active_rollout_job(conn: sqlite3.Connection, service_id: str) -> str | None:
    """Return job id for queued/running infra rollout on ``service_id``, if any."""
    sid = str(service_id or "").strip()
    if not sid:
        return None
    cur = conn.execute(
        """
        SELECT id, meta_json FROM jobs
        WHERE status IN ('queued', 'running')
        ORDER BY updated DESC
        LIMIT 200
        """
    )
    for row in cur.fetchall():
        try:
            meta = json.loads(row["meta_json"] or "{}")
        except json.JSONDecodeError:
            continue
        if not isinstance(meta, dict):
            continue
        if str(meta.get("rollout_service_id") or "") == sid:
            return str(row["id"] or "")
    return None


def list_jobs_summary(conn: sqlite3.Connection, *, limit: int = 10, offset: int = 0) -> list[dict[str, Any]]:
    lim = max(1, min(int(limit), 200))
    off = max(0, int(offset))
    cur = conn.execute(
        """
        SELECT id, kind, status, argv_json, meta_json, session_id, exit_code, container_id, created, updated
        FROM jobs
        ORDER BY updated DESC
        LIMIT ? OFFSET ?
        """,
        (lim, off),
    )
    rows: list[dict[str, Any]] = []
    for r in cur.fetchall():
        argv = json.loads(r["argv_json"] or "[]")
        preview = " ".join(str(x) for x in argv[:24])
        if len(preview) > 280:
            preview = preview[:280] + "…"
        try:
            meta = json.loads(r["meta_json"] or "{}")
        except json.JSONDecodeError:
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        jid = str(r["id"] or "")
        id_short = (jid[:10] + "…") if len(jid) > 10 else jid
        sid = r["session_id"] or ""
        rows.append(
            {
                "id": jid,
                "id_short": id_short,
                "kind": r["kind"],
                "status": r["status"],
                "session_id": sid,
                "workload_title": workload_title_for_job(str(r["kind"] or ""), sid, meta),
                "argv_preview": preview,
                "exit_code": r["exit_code"],
                "container_id": r["container_id"],
                "created": r["created"],
                "updated": r["updated"],
            }
        )
    return rows


def telemetry_time_bounds(conn: sqlite3.Connection) -> tuple[float | None, float | None, int]:
    """Return ``(min_ts, max_ts, row_count)`` for ``telemetry_samples`` (any missing -> None / 0)."""
    try:
        row = conn.execute(
            "SELECT MIN(ts) AS t0, MAX(ts) AS t1, COUNT(*) AS n FROM telemetry_samples"
        ).fetchone()
    except sqlite3.OperationalError:
        return None, None, 0
    if row is None or int(row["n"] or 0) == 0:
        return None, None, 0
    t0 = float(row["t0"]) if row["t0"] is not None else None
    t1 = float(row["t1"]) if row["t1"] is not None else None
    return t0, t1, int(row["n"] or 0)


def _telemetry_prune(conn: sqlite3.Connection) -> None:
    raw = str(os.environ.get("FLEET_TELEMETRY_RETENTION_DAYS") or "").strip()
    if not raw or raw == "0":
        return
    try:
        days = int(raw)
    except ValueError:
        return
    if days <= 0:
        return
    cutoff = time.time() - float(days) * 86400.0
    conn.execute("DELETE FROM telemetry_samples WHERE ts < ?", (cutoff,))


def _energy_ledger_row_to_public(row: sqlite3.Row | None) -> dict[str, Any]:
    if row is None:
        return {
            "rapl_kwh": 0.0,
            "gpu_kwh": 0.0,
            "total_kwh": 0.0,
            "updated_epoch": None,
            "last_sample_epoch": None,
        }
    cr = float(row["cumulative_wh_rapl"] or 0.0)
    cg = float(row["cumulative_wh_gpu"] or 0.0)
    return {
        "rapl_kwh": round(cr / 1000.0, 9),
        "gpu_kwh": round(cg / 1000.0, 9),
        "total_kwh": round((cr + cg) / 1000.0, 9),
        "updated_epoch": float(row["updated"]) if row["updated"] is not None else None,
        "last_sample_epoch": float(row["last_ts"]) if row["last_ts"] is not None else None,
    }


def get_energy_ledger(conn: sqlite3.Connection) -> dict[str, Any]:
    """Cumulative kWh derived from RAPL package counters and NVIDIA ``power.draw`` (trapezoid over sample gaps)."""
    _ensure_energy_ledger(conn)
    row = conn.execute(
        "SELECT cumulative_wh_rapl, cumulative_wh_gpu, updated, last_ts FROM fleet_energy_ledger WHERE id = 1"
    ).fetchone()
    return _energy_ledger_row_to_public(row)


def apply_energy_ledger_delta(conn: sqlite3.Connection, ts: float, energy: dict[str, Any]) -> dict[str, float]:
    """
    Advance cumulative Wh from ``energy`` vs last sample, then return kWh totals
    (``rapl_kwh``, ``gpu_kwh``, ``total_kwh``).
    """
    _ensure_energy_ledger(conn)
    row = conn.execute("SELECT * FROM fleet_energy_ledger WHERE id = 1").fetchone()
    if row is None:
        return {"rapl_kwh": 0.0, "gpu_kwh": 0.0, "total_kwh": 0.0}
    cum_r = float(row["cumulative_wh_rapl"] or 0.0)
    cum_g = float(row["cumulative_wh_gpu"] or 0.0)
    last_ts = row["last_ts"]
    last_uj = row["last_rapl_uj"]
    last_gpu_w = row["last_gpu_power_w"]

    rapl_new = energy.get("rapl_package_uj")
    if rapl_new is not None and not isinstance(rapl_new, (int, float)):
        rapl_new = None
    if rapl_new is not None:
        rapl_new = float(rapl_new)

    gpu_new = energy.get("gpu_power_draw_w_sum")
    if gpu_new is not None and not isinstance(gpu_new, (int, float)):
        gpu_new = None
    if gpu_new is not None:
        gpu_new = float(gpu_new)

    if last_ts is None:
        conn.execute(
            """
            UPDATE fleet_energy_ledger SET
                last_ts = ?,
                last_rapl_uj = ?,
                last_gpu_power_w = ?,
                updated = ?
            WHERE id = 1
            """,
            (ts, rapl_new, gpu_new, ts),
        )
    else:
        dt = float(ts) - float(last_ts)
        if dt > 0 and rapl_new is not None and last_uj is not None:
            ln = float(last_uj)
            rn = float(rapl_new)
            if rn >= ln:
                cum_r += (rn - ln) / 3_600_000_000.0
        if dt > 0:
            g0 = float(last_gpu_w) if last_gpu_w is not None else None
            g1 = gpu_new
            if g0 is not None and g1 is not None:
                cum_g += (g0 + g1) * 0.5 * dt / 3600.0
            elif g1 is not None:
                cum_g += g1 * dt / 3600.0
            elif g0 is not None:
                cum_g += g0 * dt / 3600.0
        new_last_uj = rapl_new if rapl_new is not None else last_uj
        new_last_gpu = gpu_new if gpu_new is not None else last_gpu_w
        conn.execute(
            """
            UPDATE fleet_energy_ledger SET
                cumulative_wh_rapl = ?,
                cumulative_wh_gpu = ?,
                last_ts = ?,
                last_rapl_uj = ?,
                last_gpu_power_w = ?,
                updated = ?
            WHERE id = 1
            """,
            (cum_r, cum_g, ts, new_last_uj, new_last_gpu, ts),
        )

    return {
        "rapl_kwh": round(cum_r / 1000.0, 9),
        "gpu_kwh": round(cum_g / 1000.0, 9),
        "total_kwh": round((cum_r + cum_g) / 1000.0, 9),
    }


def maybe_record_telemetry_sample(
    conn: sqlite3.Connection,
    db_path: Path,
    host: dict[str, Any],
    orchestration: dict[str, Any] | None = None,
) -> bool:
    """
    Append one host snapshot row if the wall interval has elapsed (default 60s, ``FLEET_TELEMETRY_INTERVAL_S``).

    Throttle uses the latest row timestamp in ``telemetry_samples`` so separate processes (HTTP server vs
    ``fleet-telemetry-sample`` timer) share one cadence.

    Returns True when a row was written.
    """
    try:
        interval = float(os.environ.get("FLEET_TELEMETRY_INTERVAL_S") or "60")
    except ValueError:
        interval = 60.0
    interval = max(5.0, interval)
    now = time.time()
    with _lock:
        try:
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.Error:
            return False
        try:
            row = conn.execute("SELECT MAX(ts) AS m FROM telemetry_samples").fetchone()
            last_ts = float(row["m"]) if row and row["m"] is not None else None
            if last_ts is not None and (now - last_ts) < interval:
                conn.rollback()
                return False
            energy_in = host.get("energy") if isinstance(host.get("energy"), dict) else {}
            try:
                ledger = apply_energy_ledger_delta(conn, now, energy_in)
            except sqlite3.Error:
                ledger = None
            host_out = dict(host)
            e_out = dict(energy_in)
            if ledger is not None:
                e_out["cumulative_kwh"] = ledger
            host_out["energy"] = e_out
            orch = orchestration if isinstance(orchestration, dict) else {}
            payload_obj: dict[str, Any] = {"host": host_out, "orchestration": orch}
            payload = json.dumps(payload_obj, separators=(",", ":"), default=str)
            conn.execute(
                "INSERT INTO telemetry_samples (ts, payload_json) VALUES (?, ?)",
                (now, payload),
            )
            _telemetry_prune(conn)
            telemetry_rollup.prune_old_buckets(conn)
            conn.commit()
        except sqlite3.Error:
            conn.rollback()
            raise
        except Exception:
            conn.rollback()
            raise
    try:
        telemetry_rollup.finalize_telemetry_rollup(conn, max_buckets=4)
        if telemetry_rollup.gaps_remain(conn):
            telemetry_rollup.request_background_backfill(db_path)
    except sqlite3.Error:
        pass
    return True


def list_telemetry_samples(
    conn: sqlite3.Connection, *, t0: float, t1: float, limit: int
) -> tuple[list[dict[str, Any]], bool]:
    """
    Samples with ``t0 <= ts <= t1`` ascending by ``ts``.

    Returns ``(rows, truncated)`` where ``truncated`` is True when more rows existed than ``limit``.
    """
    lim = max(1, min(int(limit), 500_000))
    # LIMIT+1 detects truncation. COUNT(*) over the same window table-scans
    # payload pages when the planner skips idx_telemetry_samples_ts, which
    # pegs a core during 5m rollup backfill on a large fleet.sqlite.
    params = (t0, t1, lim + 1)
    indexed = """
        SELECT ts, payload_json FROM telemetry_samples
        INDEXED BY idx_telemetry_samples_ts
        WHERE ts >= ? AND ts <= ?
        ORDER BY ts ASC
        LIMIT ?
    """
    plain = """
        SELECT ts, payload_json FROM telemetry_samples
        WHERE ts >= ? AND ts <= ?
        ORDER BY ts ASC
        LIMIT ?
    """
    try:
        try:
            cur = conn.execute(indexed, params)
        except sqlite3.OperationalError:
            cur = conn.execute(plain, params)
        fetched = cur.fetchall()
    except sqlite3.OperationalError:
        return [], False
    truncated = len(fetched) > lim
    rows: list[dict[str, Any]] = []
    for r in fetched[:lim]:
        try:
            raw = json.loads(r["payload_json"] or "{}")
        except json.JSONDecodeError:
            raw = {}
        if not isinstance(raw, dict):
            raw = {}
        if "host" in raw and isinstance(raw.get("host"), dict):
            host_payload: dict[str, Any] = raw["host"]
            orch = raw.get("orchestration")
            orch_out: dict[str, Any] = orch if isinstance(orch, dict) else {}
        else:
            host_payload = raw
            orch_out = {}
        rows.append({"ts": float(r["ts"]), "host": host_payload, "orchestration": orch_out})
    return rows, truncated


def _cooldown_prune(conn: sqlite3.Connection) -> None:
    raw = str(os.environ.get("FLEET_TELEMETRY_RETENTION_DAYS") or "").strip()
    if not raw or raw == "0":
        return
    try:
        days = int(raw)
    except ValueError:
        return
    if days <= 0:
        return
    cutoff = time.time() - float(days) * 86400.0
    try:
        conn.execute("DELETE FROM fleet_cooldown_events WHERE ts < ?", (cutoff,))
    except sqlite3.OperationalError:
        pass


def insert_cooldown_event(
    conn: sqlite3.Connection,
    *,
    duration_s: float,
    ts: float | None = None,
    kind: str = "thermal_llm_guard",
    meta: dict[str, Any] | None = None,
) -> int:
    """
    Record one cooldown wait. ``ts`` is wall time when the wait **finished** (defaults to now).
    ``duration_s`` must be non-negative.
    """
    d = float(duration_s)
    if d < 0 or d != d:  # NaN
        raise ValueError("duration_s must be a non-negative number")
    now = float(ts) if ts is not None else time.time()
    meta_json = json.dumps(meta, separators=(",", ":"), default=str) if meta else None
    k = (kind or "thermal_llm_guard").strip() or "thermal_llm_guard"
    with _lock:
        cur = conn.execute(
            """
            INSERT INTO fleet_cooldown_events (ts, duration_s, kind, meta_json)
            VALUES (?, ?, ?, ?)
            """,
            (now, d, k, meta_json),
        )
        _cooldown_prune(conn)
        conn.commit()
        return int(cur.lastrowid or 0)


def cooldown_time_bounds(conn: sqlite3.Connection) -> tuple[float | None, float | None, int]:
    """``(min_ts, max_ts, row_count)`` for cooldown events."""
    try:
        row = conn.execute(
            "SELECT MIN(ts) AS t0, MAX(ts) AS t1, COUNT(*) AS n FROM fleet_cooldown_events"
        ).fetchone()
    except sqlite3.OperationalError:
        return None, None, 0
    if row is None or int(row["n"] or 0) == 0:
        return None, None, 0
    t0 = float(row["t0"]) if row["t0"] is not None else None
    t1 = float(row["t1"]) if row["t1"] is not None else None
    return t0, t1, int(row["n"] or 0)


def cooldown_aggregate_s(conn: sqlite3.Connection, *, t0: float, t1: float) -> tuple[float, int]:
    """``(sum(duration_s), event_count)`` for ``t0 <= ts <= t1``."""
    try:
        row = conn.execute(
            """
            SELECT COALESCE(SUM(duration_s), 0.0) AS s, COUNT(*) AS c
            FROM fleet_cooldown_events
            WHERE ts >= ? AND ts <= ?
            """,
            (t0, t1),
        ).fetchone()
    except sqlite3.OperationalError:
        return 0.0, 0
    if row is None:
        return 0.0, 0
    s = float(row["s"] or 0.0)
    c = int(row["c"] or 0)
    return s, c


def cooldown_summary_payload(conn: sqlite3.Connection, *, period: str) -> dict[str, Any]:
    """Single-period summary for ``GET /v1/cooldown-summary``."""
    t_min, t_max, n_ev = cooldown_time_bounds(conn)
    period_key = telemetry_periods.PERIOD_ALIASES.get(period, period)
    t0, t1 = telemetry_periods.resolve_period_window(period_key, first_sample_ts=t_min)
    total_s, count = cooldown_aggregate_s(conn, t0=t0, t1=t1)
    return {
        "ok": True,
        "period": period_key,
        "period_requested": period,
        "timezone": "UTC",
        "window": {"start_epoch": t0, "end_epoch": t1},
        "total_cooldown_s": round(total_s, 6),
        "event_count": count,
        "store_bounds": {"first_ts": t_min, "last_ts": t_max if n_ev else None},
    }


def cooldown_summary_presets(conn: sqlite3.Connection) -> dict[str, Any]:
    """
    Preset windows for admin UI: today, this_week, this_month, this_year, since_first.

    Keys match :func:`telemetry_periods.resolve_period_window` where applicable.
    """
    t_min, t_max, n = cooldown_time_bounds(conn)
    presets = ("today", "this_week", "this_month", "this_year", "since_first")
    out: dict[str, Any] = {}
    for key in presets:
        try:
            t0, t1 = telemetry_periods.resolve_period_window(key, first_sample_ts=t_min)
        except ValueError:
            continue
        total_s, count = cooldown_aggregate_s(conn, t0=t0, t1=t1)
        out[key] = {
            "window": {"start_epoch": t0, "end_epoch": t1},
            "total_cooldown_s": round(total_s, 6),
            "event_count": count,
        }
    out["_store"] = {"first_ts": t_min, "last_ts": t_max, "event_count": n}
    return out


def _ensure_migration_tables(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS migrations (
            id TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            source_label TEXT,
            target_label TEXT,
            meta_json TEXT,
            bundle_state TEXT NOT NULL DEFAULT 'pending_upload',
            bundle_sha256 TEXT,
            bundle_upload_bytes INTEGER,
            bundle_uncompressed_bytes INTEGER,
            manifest_json TEXT,
            bytes_transferred INTEGER NOT NULL DEFAULT 0,
            created REAL NOT NULL,
            updated REAL NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS migration_steps (
            id TEXT PRIMARY KEY,
            migration_id TEXT NOT NULL,
            kind TEXT NOT NULL,
            status TEXT NOT NULL,
            job_id TEXT,
            sort_order INTEGER NOT NULL DEFAULT 0,
            meta_json TEXT,
            created REAL NOT NULL,
            updated REAL NOT NULL
        )
        """
    )
    conn.execute(
        "CREATE INDEX IF NOT EXISTS idx_migration_steps_migration_id ON migration_steps (migration_id)"
    )


def create_migration(
    conn: sqlite3.Connection,
    *,
    source_label: str = "",
    target_label: str = "",
    meta: dict[str, Any] | None = None,
    step_kinds: list[str] | None = None,
) -> str:
    mid = uuid.uuid4().hex
    now = time.time()
    kinds = list(step_kinds or [])
    meta_blob = json.dumps(meta or {})
    with _lock:
        conn.execute(
            """
            INSERT INTO migrations (
                id, status, source_label, target_label, meta_json,
                bundle_state, bundle_sha256, bundle_upload_bytes, bundle_uncompressed_bytes,
                manifest_json, bytes_transferred, created, updated
            ) VALUES (?, 'pending', ?, ?, ?, 'pending_upload', NULL, NULL, NULL, NULL, 0, ?, ?)
            """,
            (mid, source_label, target_label, meta_blob, now, now),
        )
        for idx, kind in enumerate(kinds):
            sid = uuid.uuid4().hex
            conn.execute(
                """
                INSERT INTO migration_steps (
                    id, migration_id, kind, status, job_id, sort_order, meta_json, created, updated
                ) VALUES (?, ?, ?, 'pending', NULL, ?, '{}', ?, ?)
                """,
                (sid, mid, str(kind), int(idx), now, now),
            )
        conn.commit()
    return mid


def _migration_row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d = dict(row)
    d["meta"] = json.loads(d.pop("meta_json") or "{}")
    manifest_raw = d.pop("manifest_json", None)
    if manifest_raw:
        try:
            d["manifest"] = json.loads(manifest_raw)
        except json.JSONDecodeError:
            d["manifest"] = None
    else:
        d["manifest"] = None
    return d


def get_migration(conn: sqlite3.Connection, migration_id: str) -> dict[str, Any] | None:
    cur = conn.execute("SELECT * FROM migrations WHERE id = ?", (migration_id,))
    row = cur.fetchone()
    if row is None:
        return None
    out = _migration_row_to_dict(row)
    out["steps"] = list_migration_steps(conn, migration_id)
    return out


def list_migration_steps(conn: sqlite3.Connection, migration_id: str) -> list[dict[str, Any]]:
    cur = conn.execute(
        """
        SELECT * FROM migration_steps
        WHERE migration_id = ?
        ORDER BY sort_order ASC, created ASC
        """,
        (migration_id,),
    )
    rows: list[dict[str, Any]] = []
    for r in cur.fetchall():
        d = dict(r)
        d["meta"] = json.loads(d.pop("meta_json") or "{}")
        rows.append(d)
    return rows


def update_migration(
    conn: sqlite3.Connection,
    migration_id: str,
    *,
    status: str | None = None,
    bundle_state: str | None = None,
    bundle_sha256: str | None = None,
    bundle_upload_bytes: int | None = None,
    bundle_uncompressed_bytes: int | None = None,
    manifest: dict[str, Any] | None = None,
    bytes_transferred: int | None = None,
    meta_patch: dict[str, Any] | None = None,
) -> bool:
    row = get_migration(conn, migration_id)
    if row is None:
        return False
    now = time.time()
    fields: list[str] = ["updated = ?"]
    vals: list[Any] = [now]
    if status is not None:
        fields.append("status = ?")
        vals.append(status)
    if bundle_state is not None:
        fields.append("bundle_state = ?")
        vals.append(bundle_state)
    if bundle_sha256 is not None:
        fields.append("bundle_sha256 = ?")
        vals.append(bundle_sha256)
    if bundle_upload_bytes is not None:
        fields.append("bundle_upload_bytes = ?")
        vals.append(int(bundle_upload_bytes))
    if bundle_uncompressed_bytes is not None:
        fields.append("bundle_uncompressed_bytes = ?")
        vals.append(int(bundle_uncompressed_bytes))
    if manifest is not None:
        fields.append("manifest_json = ?")
        vals.append(json.dumps(manifest))
    if bytes_transferred is not None:
        fields.append("bytes_transferred = ?")
        vals.append(int(bytes_transferred))
    if meta_patch is not None:
        meta = dict(row.get("meta") or {})
        meta.update(meta_patch)
        fields.append("meta_json = ?")
        vals.append(json.dumps(meta))
    vals.append(migration_id)
    with _lock:
        conn.execute(f"UPDATE migrations SET {', '.join(fields)} WHERE id = ?", vals)
        conn.commit()
    return True


def update_step(
    conn: sqlite3.Connection,
    step_id: str,
    *,
    status: str | None = None,
    job_id: str | None = None,
    meta_patch: dict[str, Any] | None = None,
) -> bool:
    cur = conn.execute("SELECT * FROM migration_steps WHERE id = ?", (step_id,))
    row = cur.fetchone()
    if row is None:
        return False
    now = time.time()
    fields: list[str] = ["updated = ?"]
    vals: list[Any] = [now]
    if status is not None:
        fields.append("status = ?")
        vals.append(status)
    if job_id is not None:
        fields.append("job_id = ?")
        vals.append(job_id)
    if meta_patch is not None:
        meta = json.loads(row["meta_json"] or "{}")
        if not isinstance(meta, dict):
            meta = {}
        meta.update(meta_patch)
        fields.append("meta_json = ?")
        vals.append(json.dumps(meta))
    vals.append(step_id)
    with _lock:
        conn.execute(f"UPDATE migration_steps SET {', '.join(fields)} WHERE id = ?", vals)
        conn.commit()
    return True


def cancel_migration(conn: sqlite3.Connection, migration_id: str) -> bool:
    return update_migration(conn, migration_id, status="cancelled")


def insert_environment_version(
    conn: sqlite3.Connection,
    *,
    environment_id: str,
    image_digest: str = "",
    schema_head: str = "",
    git_ref: str = "",
    job_id: str = "",
    backup_job_id: str = "",
    status: str = "active",
) -> str:
    vid = uuid.uuid4().hex
    now = time.time()
    env_id = str(environment_id or "").strip()
    with _lock:
        conn.execute(
            "UPDATE environment_versions SET status = 'superseded' WHERE environment_id = ? AND status = 'active'",
            (env_id,),
        )
        conn.execute(
            """
            INSERT INTO environment_versions
                (id, environment_id, created_at, image_digest, schema_head, git_ref, job_id, backup_job_id, status)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (vid, env_id, now, image_digest, schema_head, git_ref, job_id, backup_job_id, status),
        )
        conn.commit()
    return vid


def list_environment_versions(conn: sqlite3.Connection, environment_id: str) -> list[dict[str, Any]]:
    cur = conn.execute(
        """
        SELECT * FROM environment_versions
        WHERE environment_id = ?
        ORDER BY created_at DESC
        LIMIT 100
        """,
        (str(environment_id or "").strip(),),
    )
    return [dict(r) for r in cur.fetchall()]


def get_environment_version(conn: sqlite3.Connection, version_id: str) -> dict[str, Any] | None:
    cur = conn.execute("SELECT * FROM environment_versions WHERE id = ?", (str(version_id or "").strip(),))
    row = cur.fetchone()
    return dict(row) if row is not None else None
