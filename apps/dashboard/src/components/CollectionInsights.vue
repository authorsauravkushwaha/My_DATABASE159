<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef, watch } from 'vue';
import type { AggregateMetric, AggregateResult, Collection, QueryExplainResult, QueryFilter } from '@kestrel/client';
import { api, errorMessage, state } from '../lib/store';
import { downloadJson } from '../lib/schema';
import Modal from './Modal.vue';
import Icon from './Icon.vue';

const props = defineProps<{ projectId: string; collection: Collection; filters: QueryFilter[] }>();
defineEmits<{ close: [] }>();
const groupBy = ref('');
const metricField = ref('');
const result = shallowRef<AggregateResult | null>(null);
const plan = shallowRef<QueryExplainResult | null>(null);
const error = ref('');
const busy = ref(false);
const numericFields = computed(() => Object.entries(props.collection.schema.properties).filter(([, p]) => p.type === 'integer' || p.type === 'number').map(([name]) => name));
const groupFields = computed(() => Object.entries(props.collection.schema.properties).filter(([, p]) => !['array', 'object'].includes(p.type)).map(([name]) => name));
const metrics = computed<AggregateMetric[]>(() => [
  { op: 'count', alias: 'records' },
  ...(metricField.value ? (['sum', 'avg', 'min', 'max'] as const).map((op) => ({ op, field: metricField.value, alias: op })) : []),
]);
let generation = 0;
let disposed = false;
let controller: AbortController | undefined;
function invalidate() { generation++; controller?.abort(); busy.value = false; result.value = null; }
watch([groupBy, metricField], invalidate);

async function run() {
  if (disposed) return;
  controller?.abort();
  const current = ++generation;
  controller = new AbortController();
  busy.value = true; error.value = ''; result.value = null; plan.value = null;
  try {
    const [summary, explanation] = await Promise.all([
      api.value.aggregateRecords(props.projectId, props.collection.name, {
        filters: props.filters, group_by: groupBy.value ? [groupBy.value] : [],
        metrics: metrics.value, order_by: 'records', sort_dir: 'desc', limit: 100,
      }, controller.signal),
      api.value.explainRecords(props.projectId, props.collection.name, { filters: props.filters }, controller.signal),
    ]);
    if (current === generation) { result.value = summary; plan.value = explanation; }
  } catch (e) { if (current === generation) error.value = errorMessage(e); }
  finally { if (current === generation) busy.value = false; }
}
watch(() => props.collection.id, () => {
  groupBy.value = ''; metricField.value = numericFields.value[0] ?? '';
  // Let field-reset watchers finish before the initial request starts.
  queueMicrotask(() => { void run(); });
}, { immediate: true });
onBeforeUnmount(() => { disposed = true; generation++; controller?.abort(); });
function format(value: unknown) {
  if (value === null) return '—';
  return typeof value === 'number' ? new Intl.NumberFormat(undefined, { maximumFractionDigits: 6 }).format(value) : String(value);
}
</script>

<template>
  <Modal title="Collection insights" wide @close="$emit('close')">
    <div class="insights-intro"><span class="pill"><Icon name="database" :size="13" />{{ collection.name }}</span><span v-if="state.demo" class="pill neutral">Ephemeral demo · in-memory analysis</span></div>
    <p class="insights-description">Analyze the entire collection, not just the loaded page. {{ filters.length ? `${filters.length} server-query filter(s) applied.` : 'No filters applied.' }} Page search does not affect these results.</p>
    <div v-if="filters.length" class="insights-filters"><code v-for="(filter, i) in filters" :key="i">{{ filter.field }} {{ filter.op ?? 'eq' }} {{ JSON.stringify(filter.value) }}</code></div>
    <form class="insights-controls" @submit.prevent="run">
      <label>Group by<select v-model="groupBy"><option value="">Entire collection</option><option v-for="field in groupFields" :key="field" :value="field">{{ field }}</option></select></label>
      <label>Numeric field<select v-model="metricField"><option value="">Record count only</option><option v-for="field in numericFields" :key="field" :value="field">{{ field }}</option></select></label>
      <button class="button primary" :disabled="busy">{{ busy ? 'Analyzing…' : 'Run analysis' }}</button>
    </form>
    <p v-if="error" class="error-box" role="alert">{{ error }}</p>
    <div v-if="busy" class="insights-status" role="status"><span class="spinner" aria-hidden="true"></span>Scanning filtered candidates…</div>
    <template v-if="result">
      <dl class="insights-stats" aria-label="Analysis statistics">
        <div><dt>Matched records</dt><dd>{{ result.matched.toLocaleString() }}</dd></div>
        <div><dt>Total groups</dt><dd>{{ result.total_groups.toLocaleString() }}</dd></div>
        <div><dt>Candidates scanned</dt><dd>{{ result.scanned.toLocaleString() }}</dd></div>
        <div><dt>Execution time</dt><dd>{{ format(result.elapsed_ms) }} ms</dd></div>
      </dl>
      <div class="insights-results-heading"><h3>Aggregate results</h3><button class="button secondary small-button" @click="downloadJson(`${collection.name}-insights.json`, result)"><Icon name="download" :size="14" />Export analysis</button></div>
      <p v-if="result.truncated" class="insights-note" role="status">Showing the top {{ result.returned }} of {{ result.total_groups }} groups by record count. Each displayed group's calculations include all matching records.</p>
      <div v-if="result.rows.length" class="table-scroll insights-table">
        <table class="data-table">
          <thead><tr><th>{{ groupBy || 'Scope' }}</th><th v-for="metric in metrics" :key="metric.alias">{{ metric.alias }}<span v-if="metric.field" class="column-type">{{ metric.field }}</span></th></tr></thead>
          <tbody><tr v-for="(row, i) in result.rows" :key="i"><td>{{ groupBy ? format(row.group[groupBy]) : 'All matching records' }}</td><td v-for="metric in metrics" :key="metric.alias">{{ format(row.values[metric.alias]) }}</td></tr></tbody>
        </table>
      </div>
      <p v-else class="insights-status">No matching groups. Try broadening the filters.</p>
      <section v-if="plan" class="insights-plan" aria-label="Logical query plan">
        <h3>Logical query plan <span class="pill" :class="{ neutral: plan.access_path === 'collection_scan' }">{{ plan.access_path.replaceAll('_', ' ') }}</span></h3>
        <dl><div><dt>Indexes used</dt><dd>{{ plan.indexed_fields_used.join(', ') || 'None' }}</dd></div><div><dt>Predicate pushdowns</dt><dd>{{ plan.pushed_filters.length }}</dd></div><div><dt>Residual checks</dt><dd>{{ plan.residual_filters.length }}</dd></div></dl>
        <p v-for="warning in plan.warnings" :key="warning" class="insights-note">{{ warning }}</p>
        <p class="insights-note">This is a logical candidate-filter plan, not the database's physical EXPLAIN or a cost estimate. Aggregates are computed over decoded records.</p>
      </section>
    </template>
    <p class="insights-note insights-limits">Safety limits: 100,000 candidate records, 1,000 groups, and 4 MiB of group keys per analysis. Exceeding a limit returns an error, not partial totals. Missing group values share the null group.</p>
  </Modal>
</template>

<style scoped>
.insights-intro{display:flex;gap:8px;flex-wrap:wrap;margin:4px 0 12px}.insights-description{font-size:12px;color:#66765f}.insights-filters{display:flex;gap:8px;flex-wrap:wrap;margin-top:10px}.insights-filters code{background:#f1f5eb;padding:6px 8px;border-radius:5px;max-width:100%;overflow-wrap:anywhere}.insights-controls{display:flex;align-items:end;gap:12px;margin:20px 0}.insights-controls label{display:flex;flex-direction:column;gap:7px;font-size:11px;flex:1;min-width:0}.insights-controls select{width:100%;padding:10px;border:1px solid var(--border);border-radius:6px;background:white;color:var(--green);font-size:12px}.insights-stats{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));border:1px solid var(--border);background:#f7faf2;border-radius:8px;padding:16px;gap:12px;margin:20px 0}.insights-stats dt{font-size:10px;color:#7b8872}.insights-stats dd{margin:7px 0 0;font-size:20px;font-weight:600;overflow-wrap:anywhere}.insights-results-heading{display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:12px}.insights-results-heading h3,.insights-plan h3{font-size:13px}.insights-table{border:1px solid var(--border);border-radius:7px;max-height:300px}.insights-plan{margin-top:22px;padding:16px;border:1px solid var(--border);border-radius:8px}.insights-plan h3{display:flex;align-items:center;gap:10px;flex-wrap:wrap}.insights-plan dl{display:flex;gap:28px;flex-wrap:wrap;font-size:11px;margin:16px 0}.insights-plan dt{color:#7b8872}.insights-plan dd{margin:5px 0 0}.insights-note{font-size:11px;color:#7b8872;line-height:1.7;margin:7px 0}.insights-limits{border-top:1px solid var(--border);padding-top:12px;margin-top:20px}.insights-status{display:flex;align-items:center;gap:10px;padding:24px 0;font-size:12px;color:#7b8872}@media(max-width:680px){.insights-controls{flex-wrap:wrap}.insights-controls label{flex-basis:40%}.insights-stats{grid-template-columns:repeat(2,minmax(0,1fr))}.insights-stats dd{font-size:18px}.insights-results-heading{flex-wrap:wrap}}
</style>
