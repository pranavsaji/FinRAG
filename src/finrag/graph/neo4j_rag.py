"""
GraphRAG utilities on top of Neo4j.

This module encapsulates:
- Table metadata ingestion (workbook/sheet/table/topic graph)
- Metric series write/read (scoped by dataset_key to avoid cross-run contamination)
- Derived relationship for Adjusted EBITDA = Reported EBITDA + QoE
- Consistency verification: flag periods where (Adj − Rep) ≠ QoE within tolerance
"""

from __future__ import annotations

from typing import Any, Dict, List, Tuple
from neo4j import GraphDatabase


class GraphRAG:
    """
    Thin wrapper around a Neo4j driver with helpers specialized for financial RAG.

    All nodes/edges are *scoped* by a `dataset_key` so multiple runs won't contaminate
    each other when the same database is reused across sessions.
    """

    def __init__(self, uri: str, user: str, password: str):
        try:
            self.driver = GraphDatabase.driver(uri, auth=(user, password))
        except Exception:
            # Graceful fallback if Neo4j is not reachable or creds are wrong.
            self.driver = None

    def close(self) -> None:
        if self.driver:
            self.driver.close()

    # ---------- Sheet/Table metadata -------------------------------------------------

    def add_table(self, workbook: str, sheet: str, table_meta: Dict[str, Any], topics: List[str]) -> None:
        """
        Ingest a parsed table artifact into the graph, and attach topical tags.

        :param workbook: logical workbook name (sanitized)
        :param sheet: sheet name
        :param table_meta: dict with keys {csv_path, rows, cols, density}
        :param topics: list of topic labels to attach
        """
        if not self.driver:
            return
        with self.driver.session() as session:
            session.execute_write(self._create_entities, workbook, sheet, table_meta, topics)

    @staticmethod
    def _create_entities(tx, workbook: str, sheet: str, table_meta: Dict[str, Any], topics: List[str]) -> None:
        tx.run("MERGE (w:Workbook {name:$wb})", wb=workbook)
        tx.run(
            """
            MERGE (s:Sheet {name:$sheet})
            WITH s
            MATCH (w:Workbook {name:$wb})
            MERGE (w)-[:HAS_SHEET]->(s)
            """,
            sheet=sheet,
            wb=workbook,
        )
        tx.run(
            """
            CREATE (t:Table {csv_path:$path, rows:$rows, cols:$cols, density:$density})
            WITH t
            MATCH (s:Sheet {name:$sheet})
            MERGE (s)-[:HAS_TABLE]->(t)
            """,
            path=table_meta["csv_path"],
            rows=table_meta["rows"],
            cols=table_meta["cols"],
            density=table_meta["density"],
            sheet=sheet,
        )
        for topic in topics or []:
            tx.run(
                """
                MERGE (topic:Topic {label:$label})
                WITH topic
                MATCH (s:Sheet {name:$sheet})
                MERGE (s)-[:MENTIONS]->(topic)
                """,
                label=topic,
                sheet=sheet,
            )
            tx.run(
                """
                MATCH (t:Table {csv_path:$path}), (topic:Topic {label:$label})
                MERGE (t)-[:ABOUT]->(topic)
                """,
                path=table_meta["csv_path"],
                label=topic,
            )

    # ---------- Metric time-series I/O ----------------------------------------------

    def write_metric_series(
        self,
        name: str,
        unit: str,
        values: List[float],
        years: List[int] | None = None,
        dataset_key: str = "default",
    ) -> None:
        """
        Upsert a numeric time series for a named metric under a dataset scope.
        When `years` is provided, Period nodes will be keyed by (dataset_key, year),
        otherwise by (dataset_key, index).

        :param name: metric name (e.g., "Net sales")
        :param unit: display unit symbol (e.g., "$")
        :param values: numeric values (None are skipped)
        :param years: optional aligned list of years
        :param dataset_key: scope namespace
        """
        if not self.driver or not values:
            return
        with self.driver.session() as session:
            for i, val in enumerate(values):
                if val is None:
                    continue
                idx = i + 1
                if years and i < len(years) and years[i]:
                    cypher = """
                    MERGE (m:Metric {name:$name, dataset_key:$dk})
                      ON CREATE SET m.unit=$unit
                      ON MATCH SET m.unit=coalesce(m.unit, $unit)
                    MERGE (p:Period {dataset_key:$dk, year:$year})
                      ON CREATE SET p.index=$idx
                      ON MATCH SET p.index=coalesce(p.index, $idx)
                    MERGE (m)-[:FOR_PERIOD]->(p)
                    MERGE (n:Number {key:$key})
                      ON CREATE SET n.v=$val
                      ON MATCH SET n.v=$val
                    MERGE (p)-[:VALUE {metric:$name, dataset_key:$dk}]->(n)
                    """
                    params = {
                        "name": name,
                        "unit": unit,
                        "dk": dataset_key,
                        "year": int(years[i]),
                        "idx": idx,
                        "key": f"{dataset_key}:{name}:{int(years[i])}",
                        "val": float(val),
                    }
                else:
                    cypher = """
                    MERGE (m:Metric {name:$name, dataset_key:$dk})
                      ON CREATE SET m.unit=$unit
                      ON MATCH SET m.unit=coalesce(m.unit, $unit)
                    MERGE (p:Period {dataset_key:$dk, index:$idx})
                      ON CREATE SET p.year=$year_placeholder
                      ON MATCH SET p.year=coalesce(p.year, $year_placeholder)
                    MERGE (m)-[:FOR_PERIOD]->(p)
                    MERGE (n:Number {key:$key})
                      ON CREATE SET n.v=$val
                      ON MATCH SET n.v=$val
                    MERGE (p)-[:VALUE {metric:$name, dataset_key:$dk}]->(n)
                    """
                    params = {
                        "name": name,
                        "unit": unit,
                        "dk": dataset_key,
                        "idx": idx,
                        "year_placeholder": -1,
                        "key": f"{dataset_key}:{name}:idx{idx}",
                        "val": float(val),
                    }
                session.run(cypher, **params)

    def read_metric_series(self, name: str, dataset_key: str = "default") -> Tuple[List[int | None], List[float | None]]:
        """
        Read a series back in deterministic order:
        - Year-based periods first (ascending), then index-based
        :return: (labels, values) where label is the year or the index if year=-1/None
        """
        if not self.driver:
            return [], []
        with self.driver.session() as session:
            res = session.run(
                """
                MATCH (m:Metric {name:$name, dataset_key:$dk})-[:FOR_PERIOD]->(p:Period {dataset_key:$dk})
                OPTIONAL MATCH (p)-[:VALUE {metric:$name, dataset_key:$dk}]->(n:Number)
                RETURN p.year AS year, p.index AS idx, n.v AS val
                ORDER BY CASE WHEN p.year = -1 OR p.year IS NULL THEN 1 ELSE 0 END,
                         coalesce(p.year, p.index, 0), coalesce(p.index, 0)
                """,
                name=name,
                dk=dataset_key,
            ).data()
        labels, vals = [], []
        for row in res:
            label = row.get("year") if (row.get("year") not in (None, -1)) else row.get("idx")
            labels.append(label)
            vals.append(row.get("val"))
        return labels, vals

    # ---------- Derived relation + verification -------------------------------------

    def link_derived_adjusted(self, dataset_key: str = "default") -> None:
        """
        Record the derivation: Adjusted EBITDA = Reported EBITDA + QoE Total adjustments.
        """
        if not self.driver:
            return
        with self.driver.session() as session:
            session.run(
                """
                MERGE (d:Derived {formula:'Adjusted = Reported + QoE', dataset_key:$dk})
                MERGE (mAdj:Metric {name:'Adjusted EBITDA', dataset_key:$dk})
                MERGE (mRep:Metric {name:'Reported EBITDA', dataset_key:$dk})
                MERGE (mQoe:Metric {name:'QoE Total adjustments', dataset_key:$dk})
                MERGE (mAdj)-[:DERIVED_BY]->(d)
                MERGE (d)-[:DERIVED_FROM]->(mRep)
                MERGE (d)-[:DERIVED_FROM]->(mQoe)
                """,
                dk=dataset_key,
            )

    def verify_and_flag_qoe(self, dataset_key: str = "default", tol: float = 1e-3) -> List[Dict[str, Any]]:
        """
        For each period having Reported and (Adjusted or QoE Total), compute:
            delta = Adjusted - Reported
            diff  = |delta - QoE|
        If diff > tol, attach a :HAS_FLAG -> (Flag {kind:'qoe_mismatch', ...}) edge with details.

        :return: list of mismatch summaries ordered by time.
        """
        if not self.driver:
            return []
        with self.driver.session() as session:
            session.run("MERGE (:Derived {formula:'Adjusted = Reported + QoE', dataset_key:$dk})", dk=dataset_key)
            session.run(
                """
                MATCH (mRep:Metric {name:'Reported EBITDA', dataset_key:$dk})-[:FOR_PERIOD]->(p:Period {dataset_key:$dk})
                OPTIONAL MATCH (p)-[:VALUE {metric:'Reported EBITDA', dataset_key:$dk}]->(nRep:Number)
                OPTIONAL MATCH (p)-[:VALUE {metric:'Adjusted EBITDA', dataset_key:$dk}]->(nAdj:Number)
                OPTIONAL MATCH (p)-[:VALUE {metric:'QoE Total adjustments', dataset_key:$dk}]->(nQ:Number)
                WITH p, nRep, nAdj, nQ
                WHERE nRep IS NOT NULL AND (nAdj IS NOT NULL OR nQ IS NOT NULL)
                WITH p, nRep.v AS rep,
                     (CASE WHEN nAdj IS NULL THEN NULL ELSE nAdj.v END) AS adj,
                     (CASE WHEN nQ IS NULL THEN NULL ELSE nQ.v END) AS qoe
                WITH p, rep, adj, qoe,
                     (CASE WHEN rep IS NOT NULL AND adj IS NOT NULL THEN adj - rep ELSE NULL END) AS delta
                WITH p, rep, adj, qoe, delta,
                     (CASE WHEN delta IS NOT NULL AND qoe IS NOT NULL THEN abs(delta - qoe) ELSE NULL END) AS diff
                FOREACH (_ IN CASE WHEN diff IS NOT NULL AND diff > $tol THEN [1] ELSE [] END |
                  MERGE (p)-[:HAS_FLAG]->(f:Flag {kind:'qoe_mismatch', dataset_key:$dk})
                  SET f.diff = diff, f.delta = delta, f.qoe = qoe
                )
                """,
                tol=tol,
                dk=dataset_key,
            )
            data = session.run(
                """
                MATCH (p:Period {dataset_key:$dk})-[:HAS_FLAG]->(f:Flag {kind:'qoe_mismatch', dataset_key:$dk})
                RETURN p.year AS year, p.index AS idx, f.diff AS diff, f.delta AS delta, f.qoe AS qoe
                ORDER BY CASE WHEN p.year = -1 OR p.year IS NULL THEN 1 ELSE 0 END,
                         coalesce(p.year, p.index, 0), coalesce(p.index, 0)
                """,
                dk=dataset_key,
            ).data()
        mismatches: List[Dict[str, Any]] = []
        for r in data:
            label = r.get("year") if (r.get("year") not in (None, -1)) else r.get("idx")
            mismatches.append(
                {
                    "period": label,
                    "diff": r.get("diff"),
                    "delta_adj_minus_rep": r.get("delta"),
                    "qoe_total": r.get("qoe"),
                }
            )
        return mismatches
