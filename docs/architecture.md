# Architecture

Kestrel separates workspace orchestration, high-density relational/indexed storage, and sharded LSM key-value persistence so each component stays inspectable while scaling to significantly larger datasets per gigabyte of storage.

## Request Paths

```text
Browser -> Vue Dashboard (/apps/dashboard) -> @kestrel/client -> FastAPI Control & High-Capacity Data Plane (/app) -> PostgreSQL 16 / SQLite WAL
                                                                          |
                                                                          +-> (optional STORAGE_ENGINE_ADDR) Orphan prefix purge on collection/project delete

SDK / CLI -> Go Data Gateway (/gateway) -> FastAPI /internal/v1/gateway/authorize
                      |
                      +-> 16-connection TCP pool -> Sharded Go LSM Storage Engine (/engine: KSS2 compressed SSTables + Bloom + LRU cache + WAL)
```

## Components

| Component | Path | Responsibility |
| --- | --- | --- |
| Control & data plane | `app/`, `alembic/` | Users, organizations, memberships, projects, collection schemas (up to 128 fields), transparent `KZ1` Zlib record compression, secondary B-tree field indexes (`record_field_indexes`), 64-bucket hash sharding, batch/NDJSON streaming ingest & export, O(1) keyset cursor pagination, storage telemetry, project-scoped API keys, per-client rate limiting, and Prometheus metrics. |
| Storage engine | `engine/` | Multi-shard Go LSM store (`ShardedStore`) with binary batch CRC32 WAL, directory `flock`, `KSS2` Zlib block-compressed SSTables with per-block CRC32 checksums, 10-bit/key Bloom filters, shared concurrent LRU block cache, and streaming k-way merge iterators/compaction. |
| Data gateway | `gateway/` | HTTP service with a 16-connection pooled TCP client, delegated authorization, single-record CRUD (up to 512 KiB), atomic `/batch` writes (up to 5,000 items / 16 MiB), prefix collection purge, manual compaction, and live engine telemetry (`/v1/stats/{project}/{collection}`). |
| TypeScript client | `packages/client/` | Zero-dependency control/data client supporting single & batch CRUD, B-tree indexed queries, streaming NDJSON import/export, online index management, compaction, and storage stats. |
| Dashboard | `apps/dashboard/` | Vue 3 workspace with live storage density metrics, 128-field schema & secondary index builder, bulk batch/NDJSON ingestion, server-side index-accelerated query bar, keyset cursor pagination, and explicit local demo adapter. |

## Why Kestrel Stores Far Denser Datasets

Traditional BaaS stacks (such as default Supabase JSONB tables with uncompressed row-by-row PostgREST writes and `OFFSET` pagination) encounter heavy TOAST/MVCC bloat, single-row round-trip bottlenecks, and linear deep-page latency as datasets grow. Kestrel addresses all four layers:

1. **Multi-layer Compression (`KZ1` + `KSS2`)**:
   - Control-plane records above 96 bytes are transparently compressed with `KZ1\x00` Zlib framing when smaller than raw UTF-8 JSON, tracking `raw_bytes` and `stored_bytes` per record.
   - Go LSM SSTables group sorted entries into 32 KiB blocks compressed with Zlib (`KSS2`), achieving ~35× disk compression on structured JSON datasets in `engine/scale_test.go`.
2. **Bloom Filters + LRU Block Cache + Multi-Shard Concurrency**:
   - Every SSTable embeds a double-hashed Kirsch-Mitzenmacher Bloom filter (~1% false-positive rate at 10 bits/key) and sparse binary-searchable block index, bypassing disk reads on point misses while caching hot decompressed blocks in a bounded LRU cache across `N` independent FNV-1a shards.
3. **Online Secondary B-Tree Indexes & Predicate Pushdown**:
   - Scalar fields (`string`, `integer`, `number`, `boolean`) are indexed into `record_field_indexes` with `eq`, `gt`, `gte`, `lt`, `lte`, `in`, and `prefix` pushdown, avoiding full-table decompression scans.
4. **High-Throughput Batch & Constant-Memory NDJSON Streaming**:
   - `POST .../batch` and `POST .../import` ingest up to 5,000 validated records per transaction (up to 16 MiB), `GET .../export` streams full collections as NDJSON in 500-row cursor chunks without buffering in RAM, and `after=<id>` cursors keep deep pagination O(1).

## Authentication & Middleware Stack

Two caller credentials reach the same authorization core:

1. **Session JWT** (15 minutes, `type=access`): issued by `/v1/auth/*`, held in browser memory.
2. **Project-scoped API key** (`klr_<prefix>_<secret>`): minted by project admins, stored only as a SHA-256 digest, capped `reader`/`writer`, pinned to one project, expiry-optional, and revocable at any time. Authority is always the intersection of the creator's *current* membership role, the key's project scope, and its cap — organization, project-admin, and key-admin routes refuse keys outright. The Go gateway's delegated `/access` check accepts both credential types without changes.

Every request walks the ASGI stack in this order (outermost first):

```text
SecurityHeadersMiddleware  -> headers on every response, including 413/429 rejections
  MetricsMiddleware        -> request counter + latency histogram per normalized path
    RateLimitMiddleware    -> per-client fixed windows; 429 + Retry-After when exceeded
      RequestBodyLimitMiddleware -> 128 KiB / 1 MiB / 16 MiB tiered streaming caps
        FastAPI application (auth -> membership -> role/cap -> handler)
```

## Current Boundaries

- The dashboard reads/writes the control-plane database (`Record` + `RecordFieldIndex`). The Go gateway reads/writes the sharded Go LSM engine (`engine/`). Deleting a collection or project in the control plane purges matching `<project_id>/<collection>/` keys in the Go engine when `STORAGE_ENGINE_ADDR` is configured, though live dual-write replication between PostgreSQL and the Go engine is intentionally left explicit rather than hidden behind distributed two-phase commit.
- Tokens stay in memory in the browser; refresh-token rotation, MFA, and distributed Raft consensus across multiple storage nodes remain future milestones.

## Storage publication and recovery

Each LSM directory owns a checksummed, versioned `MANIFEST.json` listing live SSTables in newest-first order and the next file ID. A flush or compaction writes and fsyncs its output files, atomically publishes the entire replacement manifest, fsyncs the directory, checkpoints the WAL, and only then retires obsolete inputs. Recovery opens only the committed live set; leftover unpublished outputs and retired inputs never affect reads. An empty manifest is meaningful: compaction may have removed every record and tombstone.

If manifest publication or WAL checkpointing fails, the store retains recovery inputs and refuses further mutations until close/reopen. This includes ambiguous errors after rename but before directory fsync. Metadata corruption, unsupported versions, invalid run paths, and missing committed SSTables fail closed instead of falling back to a directory scan. Legacy directories without a manifest are adopted once using their existing filename ordering.

Sharded roots additionally own checksummed `SHARDING.json` metadata pinning the shard count and routing algorithm. An exclusive POSIX root lock serializes layout validation and startup as well as existing per-shard locks. Legacy roots require a complete, matching set of shard directories. This does not add cross-shard transactions, replication, or online resharding. The existing Windows lock implementation is not cross-process exclusive; use POSIX for these locking guarantees.

See [storage recovery and upgrades](storage-recovery.md) for operational constraints.

## Bounded analytics and logical query plans

`plan_collection_query` is shared by record queries, `/explain`, and `/aggregate`. It scopes candidates by project/collection, adds primary/secondary-index constraints, and records which filters require residual checks. Numeric candidates use conservative bounds because the index stores floating-point values; exact decoded-record checks preserve large-integer semantics. String checks account for truncated index keys.

`app/analytics.py` computes count/sum/avg/min/max over keyset chunks of decoded candidates, bounded by 100,000 candidates, 1,000 distinct groups, and 4 MiB of serialized group keys. Limits fail explicitly; output-row limits never shorten the calculation. This is operational analysis over the SQL control-plane records, not analytics over the separate Go engine or an OLAP replacement. `/explain` reports a logical plan without scanning record payloads and is not the SQL optimizer's physical EXPLAIN. See [analytics semantics and API examples](analytics.md).

## Application identity and shared datasets

Workspace `users`/`memberships` administer the platform; separate project-scoped `app_users` represent application customers. `otp_challenges` keeps only keyed digests, purpose, expiry, attempts, and consumption metadata. A per-account SQL write lock serializes sends, guesses, and consumption across SQLite/PostgreSQL, while persistent counters supplement the process-local strict auth IP limiter.

Migration `0004` introduces opt-in project authentication, per-collection application access, and `records.app_user_id`. A composite project/user foreign key prevents cross-project ownership. The application data router always constrains project, collection, and authenticated owner, reusing schema validation, compressed record storage, and field-index maintenance. Existing administrator records remain unassigned and are never exposed by opting a collection in.

Application JWTs have a separate token type, project audience, and database-backed session version. Password reset, logout-all, and account state changes revoke previous sessions and pending codes. They cannot authorize workspace or Go gateway administration. SMTP delivery requires TLS; local file delivery is explicit development-only and never served over HTTP. The dashboard uses separate client instances for customer testing and administrator access. Identity and owner links live in the SQL data plane, not replicated to the Go LSM store. See [application identity](application-identity.md) for setup, limitations, and operational requirements.
