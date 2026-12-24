import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import { createApp, h, nextTick, type App } from 'vue';
import { DemoApi } from '../lib/demo';
import { api, client, state } from '../lib/store';
import CollectionInsights from './CollectionInsights.vue';

beforeAll(() => {
  HTMLDialogElement.prototype.showModal = function () { this.open = true; };
  HTMLDialogElement.prototype.close = function () { this.open = false; };
});
let app: App | undefined;
let host: HTMLDivElement | undefined;
afterEach(() => { app?.unmount(); host?.remove(); app = undefined; api.value = client; state.demo = false; });
async function mount(demo: DemoApi) {
  api.value = demo; state.demo = true;
  const collection = (await demo.listCollections('demo-commerce'))[0]!;
  host = document.createElement('div'); document.body.append(host);
  app = createApp({ render: () => h(CollectionInsights, { projectId: 'demo-commerce', collection, filters: [] }) });
  app.mount(host); await nextTick();
}

describe('Collection insights', () => {
  it('renders initial totals and allows regrouping with an explicit rerun', async () => {
    await mount(new DemoApi());
    await vi.waitFor(() => expect(host?.textContent).toContain('All matching records'));
    expect(host?.textContent).toContain('417');
    expect(host?.textContent).toContain('in-memory');
    const group = host!.querySelector('select')!;
    group.value = 'in_stock'; group.dispatchEvent(new Event('change', { bubbles: true }));
    await nextTick();
    expect(host!.querySelector('tbody')).toBeNull(); // Never show stale totals under changed controls.
    host!.querySelector('form')!.dispatchEvent(new Event('submit', { bubbles: true, cancelable: true }));
    await vi.waitFor(() => expect(host!.querySelectorAll('tbody tr')).toHaveLength(2));
    expect(host?.textContent).toContain('218');
    expect(host?.textContent).toContain('199');
  });
  it('surfaces server errors instead of presenting partial totals', async () => {
    const demo = new DemoApi();
    vi.spyOn(demo, 'aggregateRecords').mockRejectedValue(new Error('Aggregation exceeds 1,000 groups'));
    await mount(demo);
    await vi.waitFor(() => expect(host!.querySelector('[role="alert"]')?.textContent).toContain('Aggregation exceeds 1,000 groups'));
    expect(host!.querySelector('tbody')).toBeNull();
  });
  it('aborts outstanding requests when the dialog closes', async () => {
    const demo = new DemoApi();
    const spy = vi.spyOn(demo, 'aggregateRecords').mockImplementation(() => new Promise(() => {}));
    await mount(demo);
    await vi.waitFor(() => expect(spy).toHaveBeenCalledOnce());
    const signal = spy.mock.calls[0]?.[3];
    expect(signal?.aborted).toBe(false);
    app!.unmount(); app = undefined;
    expect(signal?.aborted).toBe(true);
  });
});
