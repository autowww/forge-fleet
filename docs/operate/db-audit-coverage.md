# Database audit rule coverage

Matrix for catalog v1.0.0 after the first Fleet implementation. Status meanings:

- **fixture-validated** — evaluator and golden fixtures cover the rule boundary.
- **live-validated** — a host collector can populate the metric when enrollment and observer access exist.
- **unbound** — v1 records `UNKNOWN` / `not_collected`.
- **unsupported** — no adapter for that engine.

All 69 rules are fixture-validated by `tests/test_db_audit_eval.py`.

| ID | Profile | v1 status | Notes |
|----|---------|-----------|-------|
| FLT-001 | core | live-validated | Missing receipts include unreachable peers |
| FLT-002 | core | live-validated | Duplicate receipt keys in one run |
| FLT-003 | core | live-validated | Missing adapter, owner, or workload profile |
| FLT-004 | core | unbound | HA writer samples not collected |
| FLT-005 | core | unbound | Failure-domain replica counts not collected |
| FLT-006 | core | live-validated | Differences from the approved schema baseline; no subject until one is approved |
| FLT-007 | core | live-validated | Local collector timeout/denial/error count |
| FLT-008 | core | live-validated | Observer role attributes and write grants |
| FLT-009 | core | unbound | Volume free-space bins not collected |
| FLT-010 | core | unbound | Runway forecast not collected |
| FLT-011 | core | unbound | Route p95 bins not collected |
| FLT-012 | core | unbound | Pool pressure bins not collected |
| CAT-001 | pg16 | live-validated | Parent shapes missing from column export |
| CAT-002 | pg16 | live-validated | N/A when FK export is OID-qualified |
| CAT-003 | pg16 | live-validated | Parent/child byte rollup |
| CAT-004 | pg16 | live-validated | Text `_at` naming heuristic |
| CAT-005 | pg16 | live-validated | Zero estimate and ≥ 10 MB |
| CAT-006 | pg16 | live-validated | Top-10 share; unknown if fewer than 20 parents |
| CAT-007 | pg16 | unbound | Business-key contract not collected |
| CAT-008 | pg16 | live-validated | Zero when all constraints are validated; otherwise unknown until a deadline is declared |
| CAT-009 | pg16 | live-validated | Invalid in two samples with no index build running |
| CAT-010 | pg16 | live-validated | Identical definitions; unique, constraint, attached and invalid indexes excluded |
| CAT-011 | pg16 | unbound | Partition bounds not collected |
| CAT-012 | pg16 | unbound | Legacy object registry not collected |
| PG-001 | pg16 | unbound | Stats deltas not collected |
| PG-002 | pg16 | unbound | Dead-tuple bins not collected |
| PG-003 | pg16 | unbound | Index usage cycle not collected |
| PG-004 | pg16 | unbound | Statement spill not collected |
| PG-005 | pg16 | unbound | Execution share not collected |
| PG-006 | pg16 | live-validated | Deadlock counter delta between two samples with the same statistics reset |
| PG-007 | pg16 | unbound | Plan receipts not collected |
| PG-008 | pg16 | unbound | Estimate error plans not collected |
| PG-009 | pg16 | unbound | Slot pressure not collected |
| PG-010 | pg16 | unbound | Replica lag not collected |
| PG-011 | pg16 | unbound | Archive gaps not collected |
| PG-012 | pg16 | unbound | Recovery catalog not collected |
| PG-013 | pg16 | unbound | Restore drills not collected |
| FM-001 | forge | unbound | Market identity probes not bound |
| FM-002 | forge | unbound | Dictionary crosswalk not bound |
| FM-003 | forge | unbound | Calendar checks not bound |
| FM-004 | forge | unbound | Duplicate bar keys not bound |
| FM-005 | forge | unbound | Volume conflicts not bound |
| FM-006 | forge | unbound | Coverage conflicts not bound |
| FM-007 | forge | unbound | Rule-pack checks not bound |
| FM-008 | forge | unbound | Grain checks not bound |
| FM-009 | forge | unbound | Span checks not bound |
| FM-010 | forge | unbound | Revision replay not bound |
| FM-011 | forge | unbound | Incremental mismatch not bound |
| FM-012 | forge | unbound | LAB rewrite amplification not bound |
| RT-001 | stream | unbound | Consumer lag bins not bound |
| RT-002 | stream | unbound | False-fresh checks not bound |
| RT-003 | stream | unbound | Duplicate effects not bound |
| RT-004 | stream | unbound | Checkpoint holes not bound |
| RT-005 | stream | unbound | Overload windows not bound |
| ML-001 | ml | unbound | Future-input replay not bound |
| ML-002 | ml | unbound | Leakage graph not bound |
| ML-003 | ml | unbound | Label maturity not bound |
| ML-004 | ml | unbound | Manifest registry not bound |
| ML-005 | ml | unbound | Online/offline parity not bound |
| ML-006 | ml | unbound | Lineage registry not bound |
| ML-007 | ml | unbound | Snapshot reuse LAB not bound |
| ML-008 | ml | unbound | Analytical service LAB not bound |
| RAG-001 | rag | unbound | Access tests not bound |
| RAG-002 | rag | unbound | Temporal eligibility not bound |
| RAG-003 | rag | unbound | Citation resolution not bound |
| RAG-004 | rag | unbound | Vector compatibility not bound |
| RAG-005 | rag | unbound | Recall LAB not bound |
| RAG-006 | rag | unbound | Numeric answer audit not bound |
| RAG-007 | rag | unbound | Lexical fallback not bound |

Unsupported engines receive applicable `core` results plus an adapter gap (`FLT-003` / collector `unsupported`). They do not receive a PostgreSQL PASS.
