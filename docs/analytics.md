# Collection analytics and logical query plans

Kestrel's control/data API can summarize compressed records without exporting them or calculating totals from a single loaded page. These endpoints operate on the PostgreSQL/SQLite control-plane records, **not** the separate Go gateway's key-value store. No database migration is required.

## Dashboard

Open **Data explorer → Insights** for a selected collection with its Data API enabled.

- The initial analysis counts matching records and summarizes the first numeric field, if available.
- Choose **Group by** to split results by a scalar field, and **Numeric field** to calculate sum, average, minimum, and maximum. Choose record-count-only mode when there is no useful numeric field.
- Click **Run analysis** after changing the controls. Previous totals are cleared when the controls change so stale results cannot be mistaken for a new analysis.
- An active server-query filter is captured when Insights opens. The page's local text search does **not** constrain analytics. The dialog displays its applied filters explicitly.
- The table shows up to 100 groups ordered by record count; its statistics distinguish groups found from groups displayed. Export analysis downloads the returned rows **and** metadata, including the truncation flag. It is not an export of omitted groups or underlying records.
- The logical plan identifies candidate access paths, usable indexes, and residual predicates. In demo mode, results are explicitly labeled ephemeral/in-memory and no B-tree execution is claimed.

## Aggregate API

`POST /v1/projects/{project_id}/data/{collection}/aggregate`

Accepts the same session JWTs and project-scoped reader/writer API keys as record reads. Authorization, tenant isolation, project API enablement, request-size limits, and rate limits remain enforced. This POST endpoint does not mutate records or indexes; authenticating with an API key can still update its existing last-used metadata.

Example request for a collection with `region`, `amount`, and `paid` fields:

```json
{
  "filters": [{ "field": "paid", "op": "eq", "value": true }],
  "group_by": ["region"],
  "metrics": [
    { "op": "count", "alias": "orders" },
    { "op": "count", "field": "amount", "alias": "priced_orders" },
    { "op": "sum", "field": "amount", "alias": "revenue" },
    { "op": "avg", "field": "amount", "alias": "average_order" },
    { "op": "min", "field": "amount", "alias": "smallest_order" },
    { "op": "max", "field": "amount", "alias": "largest_order" }
  ],
  "order_by": "revenue",
  "sort_dir": "desc",
  "limit": 100
}
```

The response contains:

- `rows`: objects with separate `group` and `values` dictionaries. A row might be `{"group":{"region":"east"},"values":{"orders":2,"priced_orders":2,"revenue":40,"average_order":20,"smallest_order":10,"largest_order":30}}`.
- `matched`: records satisfying all filters, before result-group limiting.
- `scanned`: candidate records examined **after** SQL predicate pushdown, including candidates rejected by residual checks. This is not a physical disk-I/O count.
- `total_groups`, `returned`, `truncated`: distinguish the complete aggregation from its limited output. If `truncated` is true, omitted groups are not returned, but every displayed group's calculations are complete within the candidate scan.
- `index_used`, `indexed_fields_used`: secondary indexes used to narrow candidates. A primary-key lookup can be used without setting the secondary-index flag.
- `elapsed_ms`: application-side analysis time, not network latency or a database cost estimate.

### Semantics

| Operation | Meaning | No present values |
| --- | --- | --- |
| `count` without `field` | Count all matching records | `0` |
| `count` with `field` | Count records where the field exists and is not null; false, zero, and empty strings count | `0` |
| `sum` | Sum a schema-declared integer/number field | `0` |
| `avg` | Arithmetic mean of present numeric values | `null` |
| `min`, `max` | Numeric minimum/maximum | `null` |

Numeric metrics require a numeric schema field. `count(field)` also accepts non-numeric fields. Group-by fields must be declared scalar fields, including null; objects and arrays are not groupable. Missing group values and explicit null values share the null group.

With no `group_by`, even an empty result produces one row with `group: {}` and the empty-value metrics above. An empty **grouped** result produces no rows. Field names and metric aliases are kept in separate objects so they cannot overwrite each other.

All filters are ANDed and reuse the record query planner. Supported operators remain `eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `contains`, and `prefix`. Secondary indexes reduce candidates; records are decoded and verified before aggregation. Numeric index comparisons include residual checks to preserve large-integer boundary correctness despite floating-point index storage. String boundary checks also account for index truncation.

If `order_by` is set, it must be a metric alias; null metric values sort last in both directions. Ties use deterministic JSON group-key order. Without it, rows use that group-key order and `sort_dir` has no effect. Aliases must be unique, 1–63 characters, and match `^[a-z][a-z0-9_]*$`.

Integer sums/minima/maxima remain integers in the Python API; averages and floating inputs use ordinary floating-point arithmetic, not decimal/currency precision. Overflow to a non-finite result produces 422 rather than invalid JSON. JavaScript clients use `number` and therefore cannot represent all integers beyond `Number.MAX_SAFE_INTEGER` exactly.

### Resource limits

| Resource | Limit |
| --- | --- |
| Filters | 16 |
| Group-by fields | 3 unique fields |
| Metrics | 16, with unique aliases |
| Candidate records scanned | 100,000 |
| Distinct groups computed | 1,000 |
| Serialized distinct group keys | 4 MiB total |
| Returned rows | 1–1,000 (`limit`, default 100) |

Exceeding a scan/group/key budget returns **422**, never success with incomplete totals. `limit` limits output rows, **not** scan work or group accumulation. Add selective indexed filters, reduce grouping cardinality, or partition the analysis into explicitly disjoint queries when limits are exceeded. A small output limit does not bypass a resource budget.

The implementation scans decoded candidates in bounded keyset chunks with bounded group state, rather than loading all record payloads or using SQL JSON operators on compressed bytes. It is a bounded operational analytics feature, not a columnar OLAP engine. It follows the configured database transaction isolation; under concurrent writes it does not promise an immutable collection-wide snapshot across chunks. Quiesce writers or use a separate consistent database snapshot for financial/audit reporting.

## Logical query plan API

`POST /v1/projects/{project_id}/data/{collection}/explain`

Accepts the existing `/query` body:

```json
{
  "filters": [
    { "field": "region", "op": "eq", "value": "east" },
    { "field": "amount", "op": "gte", "value": 10 }
  ],
  "select": ["region", "amount"],
  "sort_dir": "desc",
  "limit": 50
}
```

The response reports:

- `access_path`: `primary_key_lookup`, `secondary_index`, or `collection_scan`.
- `indexed_fields_used`, `pushed_filters`, `residual_filters`: SQL candidate narrowing versus decoded-record checks. A filter can appear in both lists when an index yields a candidate superset that requires verification.
- `projection`, `order_by`, `limit`, `cursor_requested`, `scan_limit`.
- `warnings`: unindexed scans, residual decompression, and deferred cursor validation.

The shared logical planner does not scan record/index rows or decompress payloads to produce this explanation. Normal authorization still reads project, membership, and collection metadata. An `after` cursor is **not** resolved until query execution. The explanation is not SQL `EXPLAIN ANALYZE`: it does not execute the query, expose raw SQL, guarantee the database optimizer's physical access method, or estimate cardinality/cost. The dashboard uses its candidate-filter information alongside actual aggregation statistics.

## TypeScript client

```ts
const summary = await client.aggregateRecords(projectId, 'sales', {
  group_by: ['region'],
  metrics: [
    { op: 'count', alias: 'orders' },
    { op: 'sum', field: 'amount', alias: 'revenue' },
  ],
  order_by: 'revenue',
  sort_dir: 'desc',
});

const plan = await client.explainRecords(projectId, 'sales', {
  filters: [{ field: 'region', value: 'east' }],
});
```

Both methods accept an optional final `AbortSignal` and use the existing request timeout, same-origin proxy, authentication, and structured error handling. For a large bounded scan, explicitly configure an appropriate client `timeoutMs`; browser cancellation is not a server-side query cancellation guarantee.
