import { ApiError, type AggregateQuery, type AggregateResult, type AggregateRow, type Collection, type DataRecord, type QueryFilter } from '@kestrel/client';

/** Shared predicate semantics for the ephemeral demo, not a remote SQL engine. */
export function matchesFilter(record: DataRecord, field: string, op: string, expected: QueryFilter['value']): boolean {
  const actual = field === 'id' ? record.id : record.data[field];
  if (actual === undefined) return false;
  if (op === 'eq') return actual === expected;
  if (op === 'neq') return actual !== expected;
  if (op === 'in') return Array.isArray(expected) && expected.includes(actual);
  if (op === 'contains') {
    if (typeof actual === 'string' && typeof expected === 'string') return actual.toLowerCase().includes(expected.toLowerCase());
    return Array.isArray(actual) && actual.includes(expected);
  }
  if (op === 'prefix') return typeof actual === 'string' && typeof expected === 'string' && actual.startsWith(expected);
  if ((typeof actual === 'number' && typeof expected === 'number') || (typeof actual === 'string' && typeof expected === 'string')) {
    if (op === 'gt') return actual > expected;
    if (op === 'gte') return actual >= expected;
    if (op === 'lt') return actual < expected;
    if (op === 'lte') return actual <= expected;
  }
  return false;
}

export function validateFilters(collection: Collection, filters: QueryFilter[]) {
  for (const filter of filters) {
    if (filter.field !== 'id' && !Object.hasOwn(collection.schema.properties, filter.field)) throw new ApiError(422, `Unknown filter field: ${filter.field}`);
  }
}

export function summarizeDemoRecords(collection: Collection, records: DataRecord[], query: AggregateQuery): AggregateResult {
  const started = performance.now();
  const filters = query.filters ?? [];
  const fields = query.group_by ?? [];
  validateFilters(collection, filters);
  if (!query.metrics.length || query.metrics.length > 16 || fields.length > 3 || new Set(fields).size !== fields.length) throw new ApiError(422, 'Invalid aggregate metrics or group-by fields');
  if (new Set(query.metrics.map((m) => m.alias)).size !== query.metrics.length) throw new ApiError(422, 'Metric aliases must be unique');
  if (query.order_by && !query.metrics.some((m) => m.alias === query.order_by)) throw new ApiError(422, 'order_by must name a metric alias');
  const limit = query.limit ?? 100;
  if (!Number.isInteger(limit) || limit < 1 || limit > 1000) throw new ApiError(422, 'Limit must be between 1 and 1000');
  for (const field of fields) {
    const type = collection.schema.properties[field]?.type;
    if (!type || ['array', 'object'].includes(type)) throw new ApiError(422, `Group-by field '${field}' must be a known scalar field`);
  }
  for (const metric of query.metrics) {
    const type = metric.field ? collection.schema.properties[metric.field]?.type : undefined;
    if (metric.field && !type) throw new ApiError(422, `Unknown metric field: ${metric.field}`);
    if (metric.op !== 'count' && type !== 'integer' && type !== 'number') throw new ApiError(422, `${metric.op} requires a numeric schema field`);
  }
  if (records.length > 100_000) throw new ApiError(422, 'Aggregation exceeds 100,000 candidate records; narrow filters');
  const groups = new Map<string, { row: AggregateRow; counts: number[] }>();
  const fresh = (group: AggregateRow['group']) => ({
    row: { group, values: Object.fromEntries(query.metrics.map((m) => [m.alias, m.op === 'count' || m.op === 'sum' ? 0 : null])) } as AggregateRow,
    counts: query.metrics.map(() => 0),
  });
  if (!fields.length) groups.set('{}', fresh({}));
  let matched = 0;
  let keyBytes = 0;
  for (const record of records) {
    if (!filters.every((f) => matchesFilter(record, f.field, f.op ?? 'eq', f.value))) continue;
    matched++;
    const group = Object.fromEntries([...fields].sort().map((field) => [field, record.data[field] ?? null]));
    const key = JSON.stringify(group);
    let entry = groups.get(key);
    if (!entry) {
      if (groups.size >= 1000) throw new ApiError(422, 'Aggregation exceeds 1,000 groups');
      keyBytes += new TextEncoder().encode(key).length;
      if (keyBytes > 4 * 1024 * 1024) throw new ApiError(422, 'Aggregate group keys exceed the 4 MiB memory budget');
      entry = fresh(group); groups.set(key, entry);
    }
    query.metrics.forEach((metric, i) => {
      const value = metric.field ? record.data[metric.field] : 1;
      if (value === undefined || value === null) return;
      const prev = entry!.row.values[metric.alias] ?? 0;
      entry!.counts[i] = entry!.counts[i]! + 1;
      if (metric.op === 'count') entry!.row.values[metric.alias] = prev + 1;
      else if (typeof value === 'number') {
        const first = entry!.counts[i] === 1;
        const next = metric.op === 'min' ? (first ? value : Math.min(prev, value))
          : metric.op === 'max' ? (first ? value : Math.max(prev, value)) : prev + value;
        if (!Number.isFinite(next)) throw new ApiError(422, 'Aggregate numeric result exceeds the supported finite range');
        entry!.row.values[metric.alias] = next;
      }
    });
  }
  let rows = [...groups.entries()].sort(([a], [b]) => a < b ? -1 : a > b ? 1 : 0).map(([, entry]) => {
    query.metrics.forEach((metric, i) => {
      if (metric.op === 'avg' && entry.counts[i]) entry.row.values[metric.alias] = entry.row.values[metric.alias]! / entry.counts[i]!;
    });
    return entry.row;
  });
  if (query.order_by) {
    const alias = query.order_by;
    rows.sort((a, b) => {
      const av = a.values[alias] ?? null; const bv = b.values[alias] ?? null;
      if (av === null) return bv === null ? 0 : 1;
      if (bv === null) return -1;
      return (av - bv) * (query.sort_dir === 'asc' ? 1 : -1);
    });
  }
  const total = rows.length;
  rows = rows.slice(0, limit);
  return { collection: collection.name, rows, matched, scanned: records.length, total_groups: total, returned: rows.length, truncated: total > rows.length,
    index_used: false, indexed_fields_used: [], elapsed_ms: Math.round((performance.now() - started) * 1000) / 1000 };
}
