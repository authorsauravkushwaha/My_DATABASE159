# @kestrel/client

Dependency-free, typed TypeScript access to the Kestrel **control and high-capacity data plane**. This workspace package uses native `fetch` and requires Node 22+ or a modern browser with `AbortSignal.any` and `AbortSignal.timeout`.

```ts
import { KestrelClient, ApiError } from '@kestrel/client';

const client = new KestrelClient({ baseUrl: '/api/', timeoutMs: 15000 });
const session = await client.login({ email, password });
client.setToken(session.access_token);

await client.batchCreateRecords(projectId, 'notes', [
  { title: 'First note' },
  { title: 'Second note' },
]);

const page = await client.queryRecords(projectId, 'notes', {
  filters: [{ field: 'title', op: 'prefix', value: 'First' }],
  limit: 100,
});
```

Server-to-server code can skip interactive login by minting a project-scoped key once — `await client.createApiKey(projectId, { name: 'Nightly ingest', role: 'writer' })` returns the `klr_…` secret exactly once, after which `client.setToken(key.api_key)` authenticates reads/writes under that key's reader/writer cap.

## API

- `register`, `login`, `health`, `ready`
- `listProjects`, `createProject`, `getProject`, `getProjectStorage`, `setProjectApi`, `deleteProject`
- `listApiKeys`, `createApiKey`, `revokeApiKey`
- `listCollections`, `createCollection`, `deleteCollection`, `createIndex`, `deleteIndex`, `compactCollection`
- `listRecords`, `queryRecords`, `createRecord`, `batchCreateRecords`, `importRecordsNdjson`, `exportRecordsNdjson`, `updateRecord`, `deleteRecord`
- `setToken`, `clearToken`

Record updates merge fields on the server. Collection schemas are a closed, flat JSON Schema subset (up to 128 fields and 16 secondary B-tree indexes). Unknown fields are rejected. `listRecords` and `queryRecords` support O(1) keyset cursor pagination via `after`.

## Errors, pagination, and retries

Requests use native `fetch`; network failures, timeouts, and aborts propagate as fetch errors. Non-2xx API responses are raised as `ApiError` (with HTTP status and the server's detail payload); callers should not assume all failures are retryable. `listRecords`/`queryRecords` cursors are opaque continuation tokens: pass the returned cursor as `after` to continue, and do not synthesize or persist cursors across data/schema changes.

A timeout does **not** prove that a write failed: the server may have committed it before the response was lost. Reads can generally be retried; `createRecord`, `batchCreateRecords`, imports, and other mutations should only be retried when the caller can tolerate duplicate/replayed effects or has made the operation idempotent (for example, by reusing stable record IDs and reconciling the resulting state). The SDK does not automatically retry requests.

## Build and test

```bash
npm run build -w @kestrel/client
npm run test -w @kestrel/client
```
