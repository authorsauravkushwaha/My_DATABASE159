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

## Collection analytics and plans

```ts
const totals = await client.aggregateRecords(projectId, 'sales', {
  group_by: ['region'],
  metrics: [
    { op: 'count', alias: 'orders' },
    { op: 'sum', field: 'amount', alias: 'revenue' },
  ],
  order_by: 'revenue',
});
const plan = await client.explainRecords(projectId, 'sales', {
  filters: [{ field: 'region', value: 'east' }],
});
```

Both accept an optional final `AbortSignal`. Aggregation scans at most 100,000 candidates and computes at most 1,000 groups / 4 MiB of serialized group keys; exceeding a budget raises `ApiError(422)` rather than returning partial totals. `truncated` refers only to omitted result groups. `explainRecords` returns a logical candidate-filter plan, not a physical SQL cost estimate. These endpoints read the SQL control-plane records, not the separate Go gateway store. See [the full guide](../../docs/analytics.md) for null/empty, ordering, precision, isolation, and schema-validation semantics.

## Signup, OTP, profiles, and user datasets

Application users are separate from workspace members. Use a **separate client instance** for an application session:

```ts
const application = new KestrelClient();
const receipt = await application.applicationSignup(projectId, customerEmail);
const session = await application.verifyApplicationOtp(projectId, {
  challenge_id: receipt.challenge_id,
  code: emailedCode,
  password: chosenPassword,
  profile: { display_name: name },
});
application.setToken(session.access_token);
await application.createOwnedRecord(projectId, 'notes', { title: 'My note' });
const { records, next_cursor } = await application.listOwnedRecords(projectId, 'notes');
```

`applicationLogin` returns an email challenge after checking the password. `requestApplicationOtp` supports signup resend and password reset. `getApplicationProfile` / `updateApplicationProfile` expose only the current customer's safe profile. `logoutApplication` revokes all of that customer's sessions and pending codes; call `clearToken()` locally as well. Owner CRUD never accepts a trusted client-supplied user ID.

Admin-only `getApplicationAuth`, `setApplicationAuth`, `listApplicationUsers`, and `setApplicationUserDisabled` must use a workspace owner/admin session; project API keys cannot manage customers. See [the complete identity guide](../../docs/application-identity.md) for migration `0005`, SMTP, dev mailbox, safeguards, endpoint contracts, and deployment limitations.
