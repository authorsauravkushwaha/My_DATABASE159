import { describe, expect, it } from 'vitest';
import { DemoApi } from './demo';

const metrics = [{ op: 'count' as const, alias: 'records' }, ...(['sum', 'avg', 'min', 'max'] as const).map((op) => ({ op, field: 'price', alias: op }))];

describe('Demo analytics', () => {
  it('calculates full-collection numeric summaries and groups independently of pagination', async () => {
    const demo = new DemoApi();
    const all = await demo.aggregateRecords('demo-commerce', 'products', { metrics });
    expect(all.rows).toEqual([{ group: {}, values: { records: 3, sum: 417, avg: 139, min: 89, max: 199 } }]);
    const grouped = await demo.aggregateRecords('demo-commerce', 'products', { metrics, group_by: ['in_stock'], order_by: 'records', limit: 1 });
    expect(grouped.total_groups).toBe(2);
    expect(grouped.truncated).toBe(true);
    expect(grouped.rows[0]).toEqual({ group: { in_stock: true }, values: { records: 2, sum: 218, avg: 109, min: 89, max: 129 } });
    expect(grouped.index_used).toBe(false); // Demo does not execute real B-tree scans.
  });
  it('applies predicates, handles empty results, and honestly explains demo execution', async () => {
    const demo = new DemoApi();
    const filters = [{ field: 'price', op: 'gt' as const, value: 150 }];
    const filtered = await demo.aggregateRecords('demo-commerce', 'products', { metrics, filters });
    expect(filtered.matched).toBe(1);
    expect(filtered.rows[0]?.values.sum).toBe(199);
    const empty = await demo.aggregateRecords('demo-commerce', 'products', { metrics, filters: [{ field: 'price', value: -1 }] });
    expect(empty.rows[0]?.values).toEqual({ records: 0, sum: 0, avg: null, min: null, max: null });
    const plan = await demo.explainRecords('demo-commerce', 'products', { filters });
    expect(plan.access_path).toBe('collection_scan');
    expect(plan.residual_filters).toEqual(filters);
    expect(plan.warnings.join(' ')).toContain('in-memory');
  });
  it('validates fields, aliases, numeric metrics, and cancellation', async () => {
    const demo = new DemoApi();
    await expect(demo.aggregateRecords('demo-commerce', 'products', { metrics, group_by: ['missing'] })).rejects.toMatchObject({ status: 422 });
    await expect(demo.aggregateRecords('demo-commerce', 'products', { metrics: [{ op: 'avg', field: 'name', alias: 'x' }] })).rejects.toMatchObject({ status: 422 });
    await expect(demo.aggregateRecords('demo-commerce', 'products', { metrics: [metrics[0]!, metrics[0]!] })).rejects.toMatchObject({ status: 422 });
    await expect(demo.explainRecords('demo-commerce', 'products', { filters: [{ field: 'missing', value: 1 }] })).rejects.toMatchObject({ status: 422 });
    const controller = new AbortController(); controller.abort();
    await expect(demo.aggregateRecords('demo-commerce', 'products', { metrics }, controller.signal)).rejects.toMatchObject({ name: 'AbortError' });
  });
});
