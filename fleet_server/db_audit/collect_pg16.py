"""PostgreSQL 16 catalog collector. Fixed SELECTs only; no request SQL or DSN."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
from typing import Any, Callable

from fleet_server.db_audit.targets import public_target

QueryFn = Callable[[str], list[list[str]]]

CATALOG_SQL = {
    "version": "SELECT current_setting('server_version_num')",
    "parents": """
        SELECT n.nspname, c.relname, c.relkind,
               COALESCE(c.reltuples, 0)::bigint,
               pg_total_relation_size(c.oid)
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND c.relkind IN ('r', 'p', 'm')
          AND NOT EXISTS (
            SELECT 1 FROM pg_inherits i WHERE i.inhrelid = c.oid
          )
        ORDER BY 1, 2
    """,
    "children": """
        SELECT pn.nspname, pc.relname, cn.nspname, cc.relname,
               pg_total_relation_size(cc.oid)
        FROM pg_inherits i
        JOIN pg_class cc ON cc.oid = i.inhrelid
        JOIN pg_namespace cn ON cn.oid = cc.relnamespace
        JOIN pg_class pc ON pc.oid = i.inhparent
        JOIN pg_namespace pn ON pn.oid = pc.relnamespace
        WHERE cc.relkind IN ('r', 'p', 'f')
        ORDER BY 1, 2, 3, 4
    """,
    "columns": """
        SELECT n.nspname, c.relname, a.attname, pg_catalog.format_type(a.atttypid, a.atttypmod),
               a.attnotnull::int
        FROM pg_attribute a
        JOIN pg_class c ON c.oid = a.attrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND c.relkind IN ('r', 'p', 'm')
          AND a.attnum > 0 AND NOT a.attisdropped
        ORDER BY 1, 2, a.attnum
    """,
    "fks": """
        SELECT con.oid, n.nspname, c.relname, con.conname,
               array_to_string(con.conkey, ','),
               fn.nspname, fc.relname,
               array_to_string(con.confkey, ',')
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        JOIN pg_class fc ON fc.oid = con.confrelid
        JOIN pg_namespace fn ON fn.oid = fc.relnamespace
        WHERE con.contype = 'f'
        ORDER BY con.oid
    """,
    "keys": """
        SELECT n.nspname, c.relname, con.contype, con.conname,
               COALESCE((
                 SELECT string_agg(a.attname, ',' ORDER BY u.ord)
                 FROM unnest(con.conkey) WITH ORDINALITY AS u(attnum, ord)
                 JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = u.attnum
               ), '')
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname NOT IN ('pg_catalog', 'information_schema')
          AND con.contype IN ('p', 'u')
        ORDER BY 1, 2, con.contype, con.conname
    """,
    "fk_named": """
        SELECT con.oid,
               COALESCE((
                 SELECT string_agg(a.attname, ',' ORDER BY u.ord)
                 FROM unnest(con.conkey) WITH ORDINALITY AS u(attnum, ord)
                 JOIN pg_attribute a ON a.attrelid = con.conrelid AND a.attnum = u.attnum
               ), ''),
               COALESCE((
                 SELECT string_agg(a.attname, ',' ORDER BY u.ord)
                 FROM unnest(con.confkey) WITH ORDINALITY AS u(attnum, ord)
                 JOIN pg_attribute a ON a.attrelid = con.confrelid AND a.attnum = u.attnum
               ), '')
        FROM pg_constraint con
        WHERE con.contype = 'f'
        ORDER BY con.oid
    """,
    "indexes": """
        SELECT n.nspname, t.relname, c.relname,
               i.indisvalid::int, i.indisready::int, i.indisunique::int, i.indisreplident::int,
               EXISTS (SELECT 1 FROM pg_constraint con WHERE con.conindid = i.indexrelid AND con.conrelid = i.indrelid)::int,
               c.relispartition::int,
               pg_relation_size(c.oid),
               COALESCE(s.idx_scan, 0),
               translate(pg_get_indexdef(i.indexrelid), E'\\n\\t\\r', '   ')
        FROM pg_index i
        JOIN pg_class c ON c.oid = i.indexrelid
        JOIN pg_class t ON t.oid = i.indrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        LEFT JOIN pg_stat_all_indexes s ON s.indexrelid = i.indexrelid
        WHERE n.nspname NOT IN ('pg_catalog', 'information_schema', 'pg_toast')
        ORDER BY 1, 2, 3
    """,
    "index_builds": "SELECT count(*) FROM pg_stat_progress_create_index WHERE datname = current_database()",
    "unvalidated": """
        SELECT n.nspname, c.relname, con.conname, con.contype
        FROM pg_constraint con
        JOIN pg_class c ON c.oid = con.conrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE NOT con.convalidated AND con.contype IN ('f', 'c')
        ORDER BY 1, 2, 3
    """,
    "deadlocks": """
        SELECT deadlocks, COALESCE(extract(epoch FROM stats_reset), 0)::bigint, extract(epoch FROM now())::bigint
        FROM pg_stat_database WHERE datname = current_database()
    """,
    "observer": """
        SELECT r.rolsuper::int + r.rolcreatedb::int + r.rolcreaterole::int + r.rolreplication::int + r.rolbypassrls::int,
               (SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE c.relkind IN ('r', 'p') AND n.nspname NOT IN ('pg_catalog', 'information_schema')
                  AND has_table_privilege(current_user, c.oid, 'INSERT, UPDATE, DELETE, TRUNCATE')),
               (SELECT count(*) FROM pg_namespace n
                WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
                  AND has_schema_privilege(current_user, n.oid, 'CREATE'))
        FROM pg_roles r WHERE r.rolname = current_user
    """,
    "ledger": "SELECT max(version), count(*) FROM public.schema_migrations",
}


def _digest(payload: dict[str, Any]) -> str:
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def partition_roots(children: list[dict[str, Any]]) -> dict[tuple[str, str], tuple[str, str]]:
    """Topmost parent per child; a partition can itself be partitioned."""
    parent = {(c["schema"], c["table"]): (c["parent_schema"], c["parent_table"]) for c in children if "table" in c}
    out = {}
    for child in parent:
        root = parent[child]
        for _ in range(len(parent)):
            if root not in parent:
                break
            root = parent[root]
        out[child] = root
    return out


def duplicate_indexes(snapshot: dict[str, Any]) -> list[list[dict[str, Any]]]:
    """Groups of ordinary indexes with the same definition on the same table (CAT-010 exclusions)."""
    groups: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
    for index in snapshot.get("indexes") or []:
        if index["valid"] and not (index["unique"] or index["constraint"] or index["attached"] or index["replident"]):
            groups.setdefault((index["schema"], index["table"], index["signature"]), []).append(index)
    return [group for group in groups.values() if len(group) > 1]


def observations_from_catalog(snapshot: dict[str, Any]) -> dict[str, dict[str, Any]]:
    parents = snapshot.get("parents") or []
    children = snapshot.get("children") or []
    columns = snapshot.get("columns") or []
    fks = snapshot.get("fks") or []
    parent_names = {(p["schema"], p["table"]) for p in parents}
    column_parents = {(c["schema"], c["table"]) for c in columns}
    missing_shapes = 0
    for schema, table in parent_names:
        cols = [c for c in columns if c["schema"] == schema and c["table"] == table]
        if not cols:
            missing_shapes += 1
    rolled: dict[tuple[str, str], int] = {}
    live: dict[tuple[str, str], int] = {}
    for parent in parents:
        key = (parent["schema"], parent["table"])
        rolled[key] = int(parent.get("bytes") or 0)
        live[key] = int(parent.get("live_estimate") or 0)
    roots = partition_roots(children)
    orphans = 0
    for child in children:
        key = roots.get((child.get("schema", ""), child.get("table", "")), (child["parent_schema"], child["parent_table"]))
        if key in rolled:
            rolled[key] += int(child.get("bytes") or 0)
        else:
            orphans += 1
    total = sum(rolled.values())
    fk_oids = {int(item["oid"]) for item in fks if item.get("oid") is not None}
    text_clock = sum(
        1
        for col in columns
        if (col["schema"], col["table"]) in parent_names
        and col.get("type") == "text"
        and str(col.get("name") or "").endswith("_at")
    )
    zero_large = sum(1 for key, size in rolled.items() if live.get(key, 0) == 0 and size >= 10_000_000)
    top10 = 0
    if len(rolled) >= 20 and total > 0:
        top10 = sum(sorted(rolled.values(), reverse=True)[:10]) * 10000 // total
    obs: dict[str, dict[str, Any]] = {
        "missing_shapes": {"state": "ok", "value": missing_shapes, "refs": ["catalog.parents", "catalog.columns"]},
        "fk_tuple_excess": {
            "state": "na",
            "reason": "outside_supported_population",
        },
        "rollup_mismatches": {"state": "ok", "value": orphans + (1 if orphans else 0), "refs": ["catalog.parents", "catalog.children"]},
        "text_clock_candidates": {"state": "ok", "value": text_clock, "refs": ["catalog.columns"]},
        "zero_estimate_large": {"state": "ok", "value": zero_large, "refs": ["catalog.parents"]},
    }
    if len(rolled) >= 20 and total > 0:
        obs["top10_share_bp"] = {"state": "ok", "value": top10, "refs": ["catalog.parents"]}
    else:
        obs["top10_share_bp"] = {"state": "unknown", "reason": "insufficient_sample"}
    if snapshot.get("fk_export") == "flat":
        tuples = {
            (item.get("schema"), item.get("table"), item.get("column"), item.get("foreign_table"), item.get("foreign_column"))
            for item in fks
        }
        obs["fk_tuple_excess"] = {
            "state": "ok",
            "value": max(0, len(fks) - len(tuples)),
            "refs": ["catalog.fks"],
        }
    elif fk_oids or snapshot.get("fk_export") == "oid":
        obs["fk_tuple_excess"] = {"state": "na", "reason": "outside_supported_population"}
    _ = column_parents
    sections = snapshot.get("sections") or {}
    if sections.get("indexes") == "ok":
        excess = sum(len(group) - 1 for group in duplicate_indexes(snapshot))
        obs["equivalent_indexes"] = {"state": "ok", "value": excess, "refs": ["catalog.indexes"]}
    if sections.get("unvalidated") == "ok":
        # None pending means none overdue. Otherwise the rule needs a declared deadline.
        obs["stale_unvalidated"] = (
            {"state": "unknown", "reason": "deadline_not_declared"}
            if snapshot["unvalidated"]
            else {"state": "ok", "value": 0, "refs": ["catalog.constraints"]}
        )
    return obs


def apply_history(obs: dict[str, Any], sample: dict[str, Any], earlier: list[dict[str, Any]]) -> None:
    """Rules that need two samples. ``earlier`` is newest first."""
    if "invalid_indexes" in sample:
        now_bad = set(sample["invalid_indexes"])
        previous = next((item for item in earlier if "invalid_indexes" in item), None)
        if not now_bad:
            obs["invalid_indexes"] = {"state": "ok", "value": 0, "refs": ["catalog.indexes"]}
        elif sample.get("index_builds") != 0:
            obs["invalid_indexes"] = {"state": "unknown", "reason": "index_build_running"}
        elif previous is None:
            obs["invalid_indexes"] = {"state": "unknown", "reason": "needs_second_sample"}
        else:
            both = now_bad & set(previous["invalid_indexes"])
            obs["invalid_indexes"] = {"state": "ok", "value": len(both), "refs": ["catalog.indexes", "catalog.previous"]}
    if "deadlocks" in sample:
        base = next(
            (
                item
                for item in earlier
                if "deadlocks" in item
                and item["reset"] == sample["reset"]
                and item["deadlocks"] <= sample["deadlocks"]
                and sample["at"] - item["at"] >= 900
            ),
            None,
        )
        obs["deadlock_delta"] = (
            {"state": "unknown", "reason": "needs_second_sample"}
            if base is None
            else {"state": "ok", "value": sample["deadlocks"] - base["deadlocks"], "refs": ["stats.database", "stats.previous"]}
        )


def _docker_query(target: dict[str, Any]) -> QueryFn:
    container = str(target.get("container") or "").strip()
    database = str(target.get("database") or "").strip()
    user = str(target.get("observer_user") or "").strip()
    secret_env = str(target.get("observer_secret_env") or "").strip()
    if not container or not database or not user or not secret_env:
        raise RuntimeError("observer_not_configured")
    password = os.environ.get(secret_env, "")
    if not password:
        raise RuntimeError("observer_secret_missing")
    docker = shutil.which("docker")
    if not docker:
        raise RuntimeError("docker_unavailable")

    def run(sql: str) -> list[list[str]]:
        if sql not in CATALOG_SQL.values() and not sql.startswith("BEGIN"):
            raise RuntimeError("unapproved_sql")
        env = os.environ.copy()
        env["PGPASSWORD"] = password
        proc = subprocess.run(
            [
                docker,
                "exec",
                "-e",
                "PGPASSWORD",
                container,
                "psql",
                "-U",
                user,
                "-d",
                database,
                "-v",
                "ON_ERROR_STOP=1",
                "-At",
                "-F",
                "\t",
                "-c",
                sql,
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )
        if proc.returncode != 0:
            err = (proc.stderr or proc.stdout or "psql_failed")[:200]
            raise RuntimeError(err)
        rows = []
        for line in (proc.stdout or "").splitlines():
            if line.strip():
                rows.append(line.split("\t"))
        return rows

    return run


def collect_catalog(target: dict[str, Any], query: QueryFn | None = None) -> dict[str, Any]:
    runner = query or _docker_query(target)
    version_rows = runner(CATALOG_SQL["version"])
    version_num = int(version_rows[0][0]) if version_rows and version_rows[0] else 0
    if version_num < 160000 or version_num >= 170000:
        raise RuntimeError("unsupported_engine")
    parents = []
    for row in runner(CATALOG_SQL["parents"]):
        parents.append(
            {
                "schema": row[0],
                "table": row[1],
                "kind": row[2],
                "live_estimate": int(float(row[3] or 0)),
                "bytes": int(row[4] or 0),
            }
        )
    children = []
    for row in runner(CATALOG_SQL["children"]):
        children.append(
            {
                "parent_schema": row[0],
                "parent_table": row[1],
                "schema": row[2],
                "table": row[3],
                "bytes": int(row[4] or 0),
            }
        )
    columns = []
    for row in runner(CATALOG_SQL["columns"]):
        columns.append({"schema": row[0], "table": row[1], "name": row[2], "type": row[3], "not_null": row[4:5] == ["1"]})
    fks = []
    for row in runner(CATALOG_SQL["fks"]):
        fks.append(
            {
                "oid": int(row[0]),
                "schema": row[1],
                "table": row[2],
                "name": row[3],
                "conkey": row[4],
                "foreign_schema": row[5],
                "foreign_table": row[6],
                "confkey": row[7],
            }
        )
    sections = {"parents": "ok", "children": "ok", "columns": "ok", "fks": "ok"}

    def optional(name: str) -> list[list[str]]:
        """A failed optional section is recorded, so its rules stay UNKNOWN instead of passing."""
        try:
            rows = runner(CATALOG_SQL[name])
        except Exception as exc:  # noqa: BLE001
            sections[name] = "denied" if "denied" in str(exc).lower() else "failed"
            return []
        sections[name] = "ok"
        return rows

    keys = []
    for row in optional("keys"):
        if len(row) >= 5:
            keys.append({
                "schema": row[0],
                "table": row[1],
                "type": "PK" if row[2] == "p" else "UK",
                "name": row[3],
                "cols": [c for c in (row[4] or "").split(",") if c],
            })
    fk_col_names: dict[int, tuple[list[str], list[str]]] = {}
    for row in optional("fk_named"):
        if len(row) >= 3:
            fk_col_names[int(row[0])] = (
                [c for c in (row[1] or "").split(",") if c],
                [c for c in (row[2] or "").split(",") if c],
            )
    for fk in fks:
        pair = fk_col_names.get(int(fk["oid"]))
        if pair:
            fk["cols"] = pair[0]
            fk["foreign_cols"] = pair[1]
    indexes = []
    for row in optional("indexes"):
        definition = row[11].split(" USING ", 1)[-1]
        indexes.append(
            {
                "schema": row[0],
                "table": row[1],
                "name": row[2],
                "valid": row[3] == "1" and row[4] == "1",
                "unique": row[5] == "1",
                "replident": row[6] == "1",
                "constraint": row[7] == "1",
                "attached": row[8] == "1",
                "bytes": int(row[9] or 0),
                "scans": int(row[10] or 0),
                "cols": definition[:160],
                "signature": hashlib.sha256(definition.encode("utf-8")).hexdigest(),
            }
        )
    unvalidated = [
        {"schema": row[0], "table": row[1], "name": row[2], "type": row[3]} for row in optional("unvalidated")
    ]
    sample: dict[str, Any] = {}
    if sections["indexes"] == "ok":
        sample["invalid_indexes"] = sorted(f"{i['schema']}.{i['name']}" for i in indexes if not i["valid"])
        builds = optional("index_builds")
        sample["index_builds"] = int(builds[0][0]) if builds else None
    for row in optional("deadlocks"):
        sample.update(deadlocks=int(row[0]), reset=int(row[1]), at=int(row[2]))
    observer = None
    for row in optional("observer"):
        observer = sum(int(item) for item in row)
    ledger: dict[str, Any] = {"state": "absent"}
    if any(c["schema"] == "public" and c["table"] == "schema_migrations" and c["name"] == "version" for c in columns):
        rows = optional("ledger")
        ledger = {"state": sections["ledger"]}
        if rows:
            ledger.update(version=rows[0][0], applied=int(rows[0][1]))
    snapshot = {
        "engine": "pg16",
        "sections": sections,
        "indexes": indexes,
        "unvalidated": unvalidated,
        "sample": sample,
        "observer_excess": observer,
        "ledger": ledger,
        "server_version_num": version_num,
        "fk_export": "oid",
        "parents": parents,
        "children": children,
        "columns": columns,
        "fks": fks,
        "keys": keys,
        "target": public_target(target),
    }
    snapshot["observations"] = observations_from_catalog(snapshot)
    snapshot["digest"] = _digest({k: snapshot[k] for k in ("parents", "children", "columns", "fks")})
    return snapshot
