"""Schema map: grouping, roles and layout of the DB audit schema view."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "fleet_server" / "static"


def _table(name: str, cols: list[str], pk: list[str], fk: list[str] | None = None) -> dict:
    return {
        "schema": "public", "table": name, "kind": "r", "bytes": 8192, "live_estimate": -1,
        "partitions": 0, "pk": pk, "uks": [], "fk_cols": fk or [],
        "cols": [{"n": c, "t": "bigint"} for c in cols], "findings": [],
    }


def _fk(frm: str, to: str, col: str) -> dict:
    return {"from": f"public.{frm}", "to": f"public.{to}", "name": f"{frm}_{col}",
            "from_cols": [col], "to_cols": [col], "card": "1:N"}


SCHEMA = {
    "tables": [
        _table("ref_color", ["color_id", "label"], ["color_id"]),
        _table("widgets", ["widget_id", "color_id"], ["widget_id"], ["color_id"]),
        _table("gadgets", ["gadget_id"], ["gadget_id"]),
        _table("widget_gadgets", ["widget_id", "gadget_id"], ["widget_id", "gadget_id"], ["widget_id", "gadget_id"]),
        _table("widget_notes", ["note_id", "gadget_id"], ["note_id"]),
        _table("loose_state", ["scope_key"], ["scope_key"]),
    ],
    "fks": [
        _fk("widgets", "ref_color", "color_id"),
        _fk("widget_gadgets", "widgets", "widget_id"),
        _fk("widget_gadgets", "gadgets", "gadget_id"),
        _fk("widgets_p2026", "ref_color", "color_id"),
    ],
}


def _build(expr: str = "M.build(s)") -> dict:
    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    js = (
        f"const M=require({json.dumps(str(STATIC / 'db-schema-map.js'))});"
        "const s=JSON.parse(require('fs').readFileSync(0));"
        f"process.stdout.write(JSON.stringify({expr}))"
    )
    out = subprocess.run([node, "-e", js], input=json.dumps(SCHEMA), capture_output=True, text=True, timeout=20)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def test_every_table_is_placed_once_without_overlap() -> None:
    m = _build()
    nodes = list(m["nodes"].values())
    assert len(nodes) == len(SCHEMA["tables"])
    assert sorted(k for a in m["areas"] for k in a["keys"]) == sorted(m["nodes"])
    for i, a in enumerate(nodes):
        for b in nodes[i + 1:]:
            assert (a["x"] + a["w"] <= b["x"] or b["x"] + b["w"] <= a["x"]
                    or a["y"] + a["h"] <= b["y"] or b["y"] + b["h"] <= a["y"]), (a["k"], b["k"])


def test_roles_and_links() -> None:
    m = _build()
    role = {k.removeprefix("public."): n["role"] for k, n in m["nodes"].items()}
    assert role["ref_color"] == "dictionary"
    assert role["widget_gadgets"] == "junction"
    assert role["loose_state"] == "process"
    real = [x for x in m["links"] if not x.get("likely")]
    assert len(real) == 3, "partition child keys are not drawn"
    likely = [(x["from"], x["to"]) for x in m["links"] if x.get("likely")]
    assert likely == [("public.widget_notes", "public.gadgets")]


def test_map_is_served_and_loaded_before_its_user() -> None:
    html = (STATIC / "admin.html").read_text(encoding="utf-8")
    assert html.index("/admin/db-schema-map.js") < html.index("/admin/db-audits.js")
    main = (STATIC.parent / "main.py").read_text(encoding="utf-8")
    assert 'path == "/admin/db-schema-map.js"' in main


def test_heat_covers_tables_keys_and_links_and_follows_type_toggles() -> None:
    expr = (
        "(()=>{const t=n=>s.tables.find(x=>x.table===n);"
        "t('loose_state').pk=[];t('gadgets').findings=[{rule:'CAT-001',level:'P1',reason:'r'}];"
        "t('widgets').cols[1].t='text';const m=M.build(s),i=M.findIssues(s,m);"
        "return {i,all:M.heat(m,i),keys:M.heat(m,i,{key:true})}})()"
    )
    r = _build(expr)
    got = {(x["table"].removeprefix("public."), x["kind"], x["source"]) for x in r["i"]}
    assert ("loose_state", "key", "check") in got
    assert ("gadgets", "column", "audit") in got
    assert ("widgets", "link", "check") in got
    assert ("widget_notes", "link", "check") in got
    assert "public.widget_gadgets" not in r["all"]["tables"]
    assert list(r["keys"]["tables"]) == ["public.loose_state"]
    assert r["keys"]["links"] == {}
