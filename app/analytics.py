"""Bounded, read-only analytics over compressed control-plane records.

Filters share the record query planner. Aggregation is performed in cursor
chunks in Python because SQL cannot inspect KZ1 compressed record payloads.
Limits fail explicitly rather than returning silently incomplete aggregates.
"""
from __future__ import annotations

import json
import math
import time
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException
from sqlalchemy import tuple_
from sqlalchemy.orm import Session

from app.models import Collection, Project, Record
from app.query_engine import (
    INDEXABLE_SCALAR_TYPES,
    MAX_SCAN_PER_QUERY,
    STREAM_CHUNK_SIZE,
    matches_predicate,
    plan_collection_query,
)
from app.schemas import AggregateMetric, AggregateRequest, RecordQueryRequest

MAX_AGGREGATE_GROUPS = 1000
MAX_GROUP_KEY_BYTES = 4 << 20


def explain_collection_query(project: Project, collection: Collection, query: RecordQueryRequest) -> dict[str, Any]:
    plan = plan_collection_query(project, collection, [f.model_dump() for f in query.filters], query.select)
    warnings = []
    if plan.access_path == "collection_scan":
        warnings.append("No usable filter index: candidates are read in collection order.")
    if plan.residual_filters:
        warnings.append("Residual predicates require record decompression and post-filtering.")
    if query.after:
        warnings.append("The cursor is resolved and validated only when the query is executed.")
    return {
        "collection": collection.name,
        "access_path": plan.access_path,
        "indexed_fields_used": plan.indexed_fields,
        "pushed_filters": plan.pushed_filters,
        "residual_filters": plan.residual_filters,
        "projection": query.select,
        "order_by": [f"created_at {query.sort_dir}", f"id {query.sort_dir}"],
        "limit": query.limit,
        "cursor_requested": bool(query.after),
        "scan_limit": MAX_SCAN_PER_QUERY,
        "warnings": warnings,
    }


@dataclass
class Accumulator:
    count: int = 0
    total: int | float = 0
    low: int | float | None = None
    high: int | float | None = None

    def add(self, metric: AggregateMetric, data: dict[str, Any]) -> None:
        if metric.field is None:
            self.count += 1
            return
        value = data.get(metric.field)
        if value is None:
            return
        self.count += 1
        if metric.op == "count":
            return
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise HTTPException(422, "Numeric aggregate encountered a non-numeric stored value")
        try:
            if metric.op in {"sum", "avg"}:
                self.total += value
                if isinstance(self.total, float) and not math.isfinite(self.total):
                    raise OverflowError
        except OverflowError:
            raise HTTPException(422, "Aggregate numeric result exceeds the supported finite range")
        self.low = value if self.low is None else min(self.low, value)
        self.high = value if self.high is None else max(self.high, value)

    def result(self, op: str) -> int | float | None:
        if op == "count":
            return self.count
        if op == "sum":
            return self.total
        if op == "avg":
            if not self.count:
                return None
            try:
                value = self.total / self.count
                if not math.isfinite(value):
                    raise OverflowError
                return value
            except OverflowError:
                raise HTTPException(422, "Aggregate numeric result exceeds the supported finite range")
        return self.low if op == "min" else self.high


def aggregate_collection(
    session: Session, project: Project, collection: Collection, query: AggregateRequest,
) -> dict[str, Any]:
    started = time.perf_counter()
    properties = collection.schema_json.get("properties", {})
    for field in query.group_by:
        if field not in properties or properties[field]["type"] not in INDEXABLE_SCALAR_TYPES | {"null"}:
            raise HTTPException(422, f"Group-by field '{field}' must be a known scalar field")
    for metric in query.metrics:
        if metric.field is not None and metric.field not in properties:
            raise HTTPException(422, f"Unknown metric field: '{metric.field}'")
        if metric.op != "count" and properties[metric.field]["type"] not in {"integer", "number"}:
            raise HTTPException(422, f"{metric.op} requires a numeric schema field: '{metric.field}'")

    filters = [flt.model_dump() for flt in query.filters]
    plan = plan_collection_query(project, collection, filters)
    # JSON group keys distinguish scalar types and merge missing values with null.
    groups: dict[str, tuple[dict[str, Any], list[Accumulator]]] = {}
    if not query.group_by:
        groups["{}"] = ({}, [Accumulator() for _ in query.metrics])
    group_key_bytes = 0
    scanned = matched = 0
    anchor = None
    while True:
        stmt = plan.statement
        if anchor is not None:
            stmt = stmt.where(tuple_(Record.created_at, Record.id) > anchor)
        # One-row lookahead distinguishes an exact scan-limit fit from overflow.
        chunk_size = min(STREAM_CHUNK_SIZE, MAX_SCAN_PER_QUERY - scanned + 1)
        chunk = list(session.scalars(stmt.order_by(Record.created_at, Record.id).limit(chunk_size)))
        if not chunk:
            break
        for record in chunk:
            if scanned >= MAX_SCAN_PER_QUERY:
                raise HTTPException(422, f"Aggregation exceeds {MAX_SCAN_PER_QUERY:,} candidate records; narrow filters or add indexes")
            scanned += 1
            data = record.data
            if not all(matches_predicate(record.id, data, f["field"], f["op"], f["value"]) for f in filters):
                continue
            matched += 1
            group = {field: data.get(field) for field in query.group_by}
            key = json.dumps(group, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            if key not in groups:
                if len(groups) >= MAX_AGGREGATE_GROUPS:
                    raise HTTPException(422, f"Aggregation exceeds {MAX_AGGREGATE_GROUPS:,} groups; narrow filters or reduce group-by fields")
                group_key_bytes += len(key.encode("utf-8"))
                if group_key_bytes > MAX_GROUP_KEY_BYTES:
                    raise HTTPException(422, "Aggregate group keys exceed the 4 MiB memory budget")
                groups[key] = (group, [Accumulator() for _ in query.metrics])
            for metric, acc in zip(query.metrics, groups[key][1], strict=True):
                acc.add(metric, data)
        anchor = (chunk[-1].created_at, chunk[-1].id)
        if len(chunk) < chunk_size:
            break

    rows = [
        {"group": group, "values": {m.alias: acc.result(m.op) for m, acc in zip(query.metrics, accs, strict=True)}}
        for _, (group, accs) in sorted(groups.items())
    ]
    if query.order_by:
        present = [row for row in rows if row["values"][query.order_by] is not None]
        missing = [row for row in rows if row["values"][query.order_by] is None]
        rows = sorted(present, key=lambda row: row["values"][query.order_by], reverse=query.sort_dir == "desc") + missing
    total_groups = len(rows)
    rows = rows[:query.limit]
    return {
        "collection": collection.name,
        "rows": rows,
        "matched": matched,
        "scanned": scanned,
        "total_groups": total_groups,
        "returned": len(rows),
        "truncated": total_groups > len(rows),
        "index_used": bool(plan.indexed_fields),
        "indexed_fields_used": plan.indexed_fields,
        "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
    }
