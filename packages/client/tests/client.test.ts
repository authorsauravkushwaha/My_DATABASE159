import { describe, expect, it, vi } from 'vitest';
import { ApiError, KestrelClient } from '../src/index.ts';

function response(body: unknown, status = 200) {
  return new Response(status === 204 ? null : JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
}
const schema = { type: 'object' as const, properties: { title: { type: 'string' as const } }, required: ['title'], additionalProperties: false as const };

describe('KestrelClient', () => {
  it('uses same-origin API and never stores tokens', async () => {
    const fetch = vi.fn(async () => response([]));
    const client = new KestrelClient({ baseUrl: '/api/', fetch, token: 'secret' });
    await client.listProjects('org');
    expect(fetch).toHaveBeenCalledWith('/api/v1/organizations/org/projects', expect.objectContaining({ credentials: 'omit', headers: expect.objectContaining({ Authorization: 'Bearer secret' }) }));
    client.clearToken();
    await client.listProjects('org');
    expect(fetch.mock.calls[1]?.[1]?.headers).not.toHaveProperty('Authorization');
  });
  it('defaults to a relative API path and supports explicit absolute origins', async () => {
    const fetch = vi.fn(async () => response({ status: 'ok', service: 'kestrel' }));
    await new KestrelClient({ fetch }).health();
    expect(fetch.mock.calls[0]?.[0]).toBe('/api/health');
    await new KestrelClient({ fetch, baseUrl: 'https://api.example.com/control/' }).health();
    expect(fetch.mock.calls[1]?.[0]).toBe('https://api.example.com/control/health');
  });
  it('encodes every path segment and pagination', async () => {
    const fetch = vi.fn(async () => response([]));
    await new KestrelClient({ baseUrl: '/api/', fetch }).listRecords('p/x', 'notes ?#', { limit: 10, offset: 20 });
    expect(fetch.mock.calls[0]?.[0]).toBe('/api/v1/projects/p%2Fx/data/notes%20%3F%23?limit=10&offset=20');
  });
  it('creates validated collections and records', async () => {
    const fetch = vi.fn(async () => response({ id: 'r1', data: { title: 'Hello' } }, 201));
    const client = new KestrelClient({ fetch });
    await client.createCollection('p1', { name: 'notes', schema });
    expect(JSON.parse(String(fetch.mock.calls[0]?.[1]?.body))).toEqual({ name: 'notes', schema });
    await client.createRecord('p1', 'notes', { title: 'Hello' });
    expect(fetch.mock.calls[1]?.[1]?.method).toBe('POST');
    expect(JSON.parse(String(fetch.mock.calls[1]?.[1]?.body))).toEqual({ data: { title: 'Hello' } });
  });
  it('surfaces validation detail without leaking request headers', async () => {
    const fetch = vi.fn(async () => response({ detail: 'Missing required fields: title' }, 422));
    await expect(new KestrelClient({ fetch, token: 'secret' }).createRecord('p', 'c', {})).rejects.toEqual(new ApiError(422, 'Missing required fields: title', { detail: 'Missing required fields: title' }));
  });
  it('formats FastAPI validation arrays', async () => {
    const fetch = vi.fn(async () => response({ detail: [{ msg: 'Invalid email' }] }, 422));
    await expect(new KestrelClient({ fetch }).login({ email: 'bad', password: 'x' })).rejects.toThrow('Invalid email');
  });
  it('handles delete without parsing a body', async () => {
    const fetch = vi.fn(async () => response(null, 204));
    await expect(new KestrelClient({ fetch }).deleteRecord('p', 'c', 'r')).resolves.toBeUndefined();
  });
  it('reports proxy failures and timeouts distinctly', async () => {
    await expect(new KestrelClient({ fetch: vi.fn(async () => response({ error: 'Bad gateway' }, 502)) }).health()).rejects.toThrow('Bad gateway');
    const fetch = vi.fn((_url: string | URL | Request, init?: RequestInit) => new Promise<Response>((_resolve, reject) => {
      init?.signal?.addEventListener('abort', () => reject(new Error('aborted')));
    }));
    await expect(new KestrelClient({ fetch, timeoutMs: 10 }).health()).rejects.toThrow('Request timed out');
  });
  it('rejects insecure and credential-bearing base URLs', () => {
    expect(() => new KestrelClient({ baseUrl: 'file:///tmp/test' })).toThrow('HTTP(S)');
    expect(() => new KestrelClient({ baseUrl: 'https://user:pass@example.com' })).toThrow('credentials');
  });
  it('manages project API keys with one-time secrets', async () => {
    const summary = { id: 'k1', project_id: 'p1', name: 'CI writer', role: 'writer' as const, key_prefix: 'a'.repeat(16), created_by: 'u1', created_at: '2026-11-04T00:00:00Z', expires_at: null, last_used_at: null, revoked_at: null };
    const created = { ...summary, api_key: `klr_${'a'.repeat(16)}_${'b'.repeat(32)}` };
    const fetch = vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method === 'POST') return response(created, 201);
      if (init?.method === 'DELETE') return response(null, 204);
      return response([summary]);
    });
    const client = new KestrelClient({ fetch, token: 'tok' });

    const listed = await client.listApiKeys('p1');
    expect(fetch.mock.calls[0]?.[0]).toBe('/api/v1/projects/p1/api-keys');
    expect(listed).toHaveLength(1);
    expect(listed[0]).not.toHaveProperty('api_key');

    const minted = await client.createApiKey('p1', { name: 'CI writer', role: 'writer' });
    expect(fetch.mock.calls[1]?.[1]?.method).toBe('POST');
    expect(JSON.parse(String(fetch.mock.calls[1]?.[1]?.body))).toEqual({ name: 'CI writer', role: 'writer' });
    expect(minted.api_key).toMatch(/^klr_[0-9a-f]{16}_[0-9a-f]{32}$/);

    await client.revokeApiKey('p1', 'k1');
    expect(fetch.mock.calls[2]?.[0]).toBe('/api/v1/projects/p1/api-keys/k1');
    expect(fetch.mock.calls[2]?.[1]?.method).toBe('DELETE');
  });
  it('supports batch ingestion, indexed queries, storage telemetry, and NDJSON export/import', async () => {
    const fetch = vi.fn(async (url: string) => {
      if (url.endsWith('/export')) {
        return new Response('{"id":"r1","data":{"title":"One"}}\n', { status: 200, headers: { 'Content-Type': 'application/x-ndjson' } });
      }
      return response({ inserted: 2, ids: ['r1', 'r2'], raw_bytes: 200, stored_bytes: 80, saved_bytes: 120, compression_ratio: 2.5 }, 201);
    });
    const client = new KestrelClient({ fetch, token: 'tok' });
    const batchRes = await client.batchCreateRecords('p1', 'notes', [{ title: 'One' }, { title: 'Two' }]);
    expect(batchRes.inserted).toBe(2);
    expect(fetch.mock.calls[0]?.[0]).toBe('/api/v1/projects/p1/data/notes/batch');

    await client.importRecordsNdjson('p1', 'notes', '{"title":"One"}\n{"title":"Two"}');
    expect(fetch.mock.calls[1]?.[0]).toBe('/api/v1/projects/p1/data/notes/import');

    const ndjson = await client.exportRecordsNdjson('p1', 'notes');
    expect(ndjson).toContain('"title":"One"');

    await client.queryRecords('p1', 'notes', { filters: [{ field: 'title', op: 'prefix', value: 'O' }], limit: 50, after: 'r1' });
    expect(fetch.mock.calls[3]?.[0]).toBe('/api/v1/projects/p1/data/notes/query');
  });
});

describe('analytics client', () => {
  it('encodes aggregate/explain paths, JSON bodies, and auth with cancellable requests', async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => response({ rows: [], matched: 0 }));
    const client = new KestrelClient({ fetch, token: 'read-only-key' });
    const controller = new AbortController();
    const query = { filters: [{ field: 'price', op: 'gte' as const, value: 10 }], group_by: ['in_stock'], metrics: [{ op: 'sum' as const, field: 'price', alias: 'total' }] };
    await client.aggregateRecords('project/id', 'sales #', query, controller.signal);
    expect(fetch.mock.calls[0]?.[0]).toBe('/api/v1/projects/project%2Fid/data/sales%20%23/aggregate');
    expect(JSON.parse(String(fetch.mock.calls[0]?.[1]?.body))).toEqual(query);
    expect(fetch.mock.calls[0]?.[1]?.headers).toMatchObject({ Authorization: 'Bearer read-only-key', 'Content-Type': 'application/json' });
    await client.explainRecords('project/id', 'sales #', { filters: query.filters }, controller.signal);
    expect(fetch.mock.calls[1]?.[0]).toBe('/api/v1/projects/project%2Fid/data/sales%20%23/explain');
    expect(JSON.parse(String(fetch.mock.calls[1]?.[1]?.body))).toEqual({ filters: query.filters });
    controller.abort();
    expect(fetch.mock.calls[0]?.[1]?.signal?.aborted).toBe(true);
  });
  it('propagates aggregate safety-limit errors', async () => {
    const client = new KestrelClient({ fetch: vi.fn(async () => response({ detail: 'Aggregation exceeds 1,000 groups' }, 422)) });
    await expect(client.aggregateRecords('p', 'sales', { metrics: [{ op: 'count', alias: 'rows' }] })).rejects.toMatchObject({ status: 422, message: 'Aggregation exceeds 1,000 groups' });
  });
});

describe('project application identity', () => {
  it('keeps application and workspace tokens in separate clients and encodes all routes', async () => {
    const fetch = vi.fn(async (_url: string, _init?: RequestInit) => response({ challenge_id: 'opaque', expires_in: 600, message: 'If eligible, a verification code has been sent.' }, 202));
    const workspace = new KestrelClient({ fetch, token: 'workspace-session' });
    const application = new KestrelClient({ fetch });
    await workspace.getApplicationAuth('p/id');
    await workspace.setApplicationAuth('p/id', { enabled: true, enabled_collections: ['notes'] });
    await application.applicationSignup('p/id', 'customer@example.com');
    expect(fetch.mock.calls[0]?.[0]).toBe('/api/v1/projects/p%2Fid/app-auth');
    expect(fetch.mock.calls[0]?.[1]?.headers).toHaveProperty('Authorization', 'Bearer workspace-session');
    expect(fetch.mock.calls[2]?.[0]).toBe('/api/v1/app/p%2Fid/auth/signup');
    expect(fetch.mock.calls[2]?.[1]?.headers).not.toHaveProperty('Authorization');
    await application.verifyApplicationOtp('p/id', { challenge_id: 'opaque', code: '123456', password: 'a-long-password-123' });
    application.setToken('app-session');
    await application.createOwnedRecord('p/id', 'notes #', { title: 'My record' });
    expect(fetch.mock.calls[4]?.[0]).toBe('/api/v1/app/p%2Fid/data/notes%20%23');
    expect(fetch.mock.calls[4]?.[1]?.headers).toHaveProperty('Authorization', 'Bearer app-session');
    expect(JSON.parse(String(fetch.mock.calls[4]?.[1]?.body))).toEqual({ data: { title: 'My record' } });
    await workspace.listApplicationUsers('p/id', { after: 'u/id', limit: 10 });
    expect(fetch.mock.calls[5]?.[0]).toBe('/api/v1/projects/p%2Fid/app-users?limit=10&after=u%2Fid');
    await application.listOwnedRecords('p/id', 'notes #', { after: 'r/id' });
    expect(fetch.mock.calls[6]?.[0]).toBe('/api/v1/app/p%2Fid/data/notes%20%23?limit=50&after=r%2Fid');
    await application.requestApplicationOtp('p/id', { email: 'customer@example.com', purpose: 'password_reset' });
    expect(JSON.parse(String(fetch.mock.calls[7]?.[1]?.body))).toEqual({ email: 'customer@example.com', purpose: 'password_reset' });
    expect(fetch.mock.calls[5]?.[1]?.headers).toHaveProperty('Authorization', 'Bearer workspace-session');
  });
});
