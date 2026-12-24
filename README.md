# Kestrel

Kestrel is an open, high-density database platform built for clarity and dataset scale: a FastAPI control & data plane with transparent payload compression and secondary B-tree indexes, a sharded Go LSM-tree storage engine with block-compressed SSTables and Bloom filters, an authorizing Go HTTP gateway, a dependency-free TypeScript client, and a Vue workspace dashboard.

[![CI](https://github.com/authorsauravkushwaha/My_DATABASE159/actions/workflows/ci.yml/badge.svg)](https://github.com/authorsauravkushwaha/My_DATABASE159/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-214e3e.svg)](LICENSE)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-214e3e.svg)](https://www.python.org/)
[![Go 1.22+](https://img.shields.io/badge/go-1.22%2B-214e3e.svg)](https://go.dev/)
[![Vue 3 + TypeScript](https://img.shields.io/badge/Vue-3%20%7C%20TypeScript-214e3e.svg)](apps/dashboard/)
[![API keys · rate limits · metrics](https://img.shields.io/badge/v0.3-API%20keys%20%C2%B7%20rate%20limits%20%C2%B7%20metrics-214e3e.svg)](CHANGELOG.md)

## Why Kestrel Stores Much Larger Datasets per GB

Default BaaS setups (such as uncompressed Supabase JSONB tables accessed via single-row REST calls and `OFFSET` pagination) hit TOAST/MVCC storage amplification, round-trip write bottlenecks, and slow deep scans as datasets scale. Kestrel upgrades every layer of the stack:

| Capability | Typical Default BaaS Setup | Kestrel High-Capacity Architecture |
| --- | --- | --- |
| **Record storage density** | Uncompressed JSON/JSONB rows + MVCC bloat | **Transparent `KZ1` Zlib record compression** in SQL + **`KSS2` 32 KiB block-compressed SSTables** (~35× compression on structured JSON in `engine/scale_test.go`) |
| **Point lookups & read I/O** | Full JSONB fetch or manual SQL expression DDL | **Online secondary B-tree field indexes** (`record_field_indexes`) + **10-bit/key SSTable Bloom filters** + **shared concurrent LRU block cache** |
| **Write throughput** | Single-row HTTP round-trips | **Atomic `/batch` & `/import` NDJSON endpoints** (up to **5,000 records / 16 MiB** per call) + **pooled 16-conn gateway** + **binary batch WAL** across **`N` LSM hash shards** |
| **Deep pagination & exports** | Linear `OFFSET` scans & buffered JSON responses | **O(1) keyset cursor pagination** (`after=<id>`) + **constant-memory streaming NDJSON `/export`** |
| **Schema capacity** | Ad-hoc or rigid DDL migrations | Closed, validated schemas up to **128 fields**, **512 KiB per record**, **16 secondary indexes**, and **64 virtual hash shards** |

## Architecture

```mermaid
flowchart LR
    subgraph Clients
        B[Vue 3 dashboard]
        S[TypeScript SDK / CI jobs]
    end

    subgraph Control_plane["FastAPI control & data plane (app/)"]
        API["REST API<br/>JWT sessions · project-scoped API keys<br/>rate limits · Prometheus /metrics"]
        PG[(PostgreSQL 16<br/>or SQLite WAL)]
        API --> PG
    end

    subgraph Storage_plane["Go storage plane"]
        GW[HTTP gateway<br/>pooled + delegated auth]
        ENG[Sharded LSM engine<br/>KSS2 SSTables · Bloom · WAL]
        GW --> ENG
    end

    B -->|same-origin /api/| API
    S -->|Bearer klr_ API key| API
    S --> GW
    GW -->|authorize via| API
```

- **`app/` — FastAPI Control & High-Capacity Data Plane**: Manages users, organizations, memberships, projects, collection schemas, `KZ1`-compressed records, online secondary B-tree indexes, predicate-pushdown `/query`, `/batch`, streaming NDJSON `/import` & `/export`, `/compact`, `/storage` telemetry, project-scoped API keys, per-client fixed-window rate limiting, and Prometheus metrics. Supports PostgreSQL 16 and tuned WAL-mode SQLite.
- **`engine/` — Sharded Go LSM Storage Engine**: Multi-shard LSM-tree (`ShardedStore`) featuring binary batch CRC32 WAL, exclusive directory `flock`, `KSS2` Zlib block-compressed SSTables with per-block CRC32 checksums, Kirsch-Mitzenmacher Bloom filters, shared LRU block cache, streaming k-way merge compaction, atomic checksummed live-run manifests, and persisted shard-layout validation.
- **`gateway/` — Pooled Go HTTP Data Gateway**: Authorizes bearer tokens (sessions or API keys) through FastAPI (`/internal/v1/gateway/authorize`) and serves single-record CRUD, 5,000-op `/batch`, collection `DELETE` prefix purge, `/compact`, and `/v1/stats/{project}/{collection}` over a 16-connection auto-reconnecting TCP pool.
- **`packages/client/` — `@kestrel/client`**: Zero-dependency TypeScript SDK supporting single & batch CRUD, B-tree indexed queries, cursor pagination, streaming NDJSON import/export, index management, API-key lifecycle, compaction, and storage telemetry.
- **`apps/dashboard/` — Vue 3 Workspace**: Calm interface for managing projects, 128-field schemas, online B-tree indexes, bulk batch/NDJSON ingestion, server-side indexed queries, API keys with one-time secret display, and real-time compression density metrics.

## Current storage-engine limitations

The Go engine is experimental; do not rely on it as the sole copy of critical data. Keep tested backups. In particular:

- A batch is atomic within one shard, but a batch spanning shards can partially commit if a shard fails. Gateway collection batches route to one shard; arbitrary engine-level batches may not.
- The shard count and routing algorithm are pinned in checksummed `SHARDING.json` metadata. Reopening with a different count, a missing shard, or the wrong single/sharded store mode is rejected; online resharding is not implemented.
- Flush and compaction publish their live SSTable set through an atomic, checksummed `MANIFEST.json` before checkpointing the WAL or deleting old files. Recovery ignores unpublished/superseded files, preventing tombstone resurrection after interrupted compaction. This relies on a filesystem honoring atomic rename and file/directory `fsync`; it is not replication or point-in-time recovery.
- Existing engine directories are adopted automatically on first open. **Back up the complete stopped engine directory before upgrading. Never delete the metadata files to bypass errors or run an older engine against an upgraded directory.** See [storage recovery and upgrades](docs/storage-recovery.md).

## Quickstart with Docker Compose

Prerequisites: Docker 24+ with Docker Compose v2, plus Bash and Python 3 or OpenSSL to generate `.env`.

```bash
bash scripts/setup.sh --env-only
docker compose up --build
```

Open `http://localhost:3000` for the dashboard, `http://localhost:8000/health` for the FastAPI control/data plane, `http://localhost:8000/metrics` for Prometheus scrape output, and `http://localhost:8100/health` for the Go data gateway (backed by a 4-shard Go LSM storage engine).

## Local Development Without Docker

Prerequisites: Python 3.11+, Node.js 22+ with npm 10+, and Go 1.22+ for `engine/` and `gateway/`.

```bash
bash scripts/setup.sh
bash scripts/dev.sh
```

`scripts/dev.sh` runs `alembic upgrade head`, starts FastAPI on `http://127.0.0.1:8000`, and starts the Vite dashboard on `http://127.0.0.1:5173` with `/api` proxied to FastAPI.

## High-Capacity API Highlights

| Endpoint | Description |
| --- | --- |
| `POST /v1/app/{id}/auth/signup` · `/auth/login` · `/auth/otp/verify` | Project customer signup and password-plus-email-OTP login, separate from administrator sessions. |
| `POST /v1/app/{id}/auth/otp/request` · `/auth/logout` | Signup resend/password recovery and all-session revocation. |
| `GET/PATCH /v1/app/{id}/me` · `/data/{collection}` | Application profile and owner-scoped collection CRUD. |
| `GET/PATCH /v1/projects/{id}/app-auth` · `GET /app-users` | Owner/admin settings, delivery status, customer directory, and account disabling. |
| `POST /v1/projects/{id}/data/{collection}/batch` | Atomic compressed batch insert of up to **5,000 records** (16 MiB max). |
| `POST /v1/projects/{id}/data/{collection}/import` | Bulk ingest newline-delimited JSON (`application/x-ndjson`). |
| `GET /v1/projects/{id}/data/{collection}/export` | Constant-memory streaming NDJSON export of an entire collection. |
| `POST /v1/projects/{id}/data/{collection}/aggregate` | Bounded count/sum/avg/min/max analytics with up to 3 group-by fields, indexed filters, deterministic ranking, and explicit resource-limit errors. |
| `POST /v1/projects/{id}/data/{collection}/explain` | Read-only logical query plan: candidate access path, index pushdowns, residual checks, projection, and scan budget. |
| `POST /v1/projects/{id}/data/{collection}/query` | Predicate-pushdown query (`eq`, `neq`, `gt`, `gte`, `lt`, `lte`, `in`, `contains`, `prefix`) with B-tree index acceleration and `after` cursor. |
| `POST /v1/projects/{id}/collections/{collection}/indexes` | Online creation & backfill of a secondary B-tree scalar field index. |
| `POST /v1/projects/{id}/collections/{collection}/compact` | Re-compress uncompressed records and return updated storage savings. |
| `GET /v1/projects/{id}/storage` | Per-project and per-collection raw bytes, stored bytes, compression ratio, shard spread, and LSM engine stats. |
| `POST/GET /v1/projects/{id}/api-keys` · `DELETE .../api-keys/{key}` | Mint (secret shown once), list, and revoke project-scoped `reader`/`writer` API keys with optional expiry. |
| `GET /metrics` | Prometheus text metrics: request counters, latency histograms, build info (optionally gated by `METRICS_TOKEN`). |
| `GET /v1/organizations/{id}/audit-events` | Owner/admin-only, tenant-scoped audit history for project, collection, and API-key administrative changes; paginated with `before_id`. |

Authentication accepts either a 15-minute session JWT or a project-scoped `klr_…` API key. Two fixed-window rate limiters ship in-process — a strict per-IP window on `/v1/auth/*` (default 20/min) and a global window (default 1200/min), tunable via `RATE_LIMIT_*` environment variables.

## Signup, email OTP, profiles, and user-owned datasets

Open **Application users** to manage your application's customers alongside its datasets. Application identities are project-scoped and separate from workspace administrators. Signup requires email verification; login requires a password and fresh email OTP. Password reset, bounded JSON profiles, account disabling, and session revocation are included.

- `app_users` and `otp_challenges` live beside project collections and compressed records in the same PostgreSQL/SQLite database.
- Record ownership is linked by `app_user_id` and a composite project/user foreign key. Public users can only read/write their own records in explicitly opted-in collections. Existing workspace datasets remain private.
- The dashboard shows pending/verified/disabled customers, owned-record counts, delivery status, and a real signup → OTP → user-data test flow. Data explorer shows each record's owner.
- OTP codes expire in 10 minutes, allow five attempts, and have persistent per-account resend quotas. Passwords use PBKDF2 hashing; production codes use keyed digests and are never returned by the API.

**Setup:** run `alembic upgrade head` for migration **0005**, configure SMTP, and enable project authentication plus selected collections in **Application users**. Without delivery configuration the OTP API fails closed. For local-only testing explicitly use `APP_ENV=development` and `OTP_DELIVERY=file`; codes go to the private, ignored `.kestrel/otp-outbox.ndjson` mailbox.

See [application identity setup, endpoint reference, SDK examples, and security boundaries](docs/application-identity.md). This does not add SMS OTP or automatically replicate identity into the experimental Go engine.

## Collection Insights

Open **Data explorer → Insights** to analyze a full collection (or its active server-query filter), group records by a scalar field, and calculate count, sum, average, minimum, and maximum. Inspect the logical candidate-filter plan and export the returned analysis with its metadata. The API and TypeScript SDK support up to three grouping fields and sixteen metrics. Safety budgets fail explicitly rather than silently returning partial totals. See the [analytics and query-plan guide](docs/analytics.md) for examples, limits, precision, and isolation semantics.

## Verification

```bash
bash scripts/check.sh
```

Runs workspace dependency checks, Ruff linting, Python unit/migration/high-capacity/API-key/observability/gateway-integration tests, Go `engine` and `gateway` `-race` tests, TypeScript client tests, dashboard Vitest tests, `vue-tsc` typechecking, ESLint, and production builds.

## License

[MIT](LICENSE)
