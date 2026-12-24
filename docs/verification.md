# Release verification

## PR integration with current main

Resolved overlapping manifest implementations while preserving main's audit events, compressed-input bounds, WAL fuzz coverage, gateway validation, and export-session cleanup. Application identity now uses migration `0005` after main's existing audit-events migration `0004`. Added tests for upgrading main's original unwrapped manifest without resurrecting stale runs.

Reverified after integration: **83 Python tests passed**, 1 PostgreSQL test skipped; **31 SDK/dashboard tests passed**; engine/gateway race tests and Go vet passed; ESLint, Ruff, TypeScript/vue-tsc, production builds, and migration round trips passed. The original PR CI also passed browser, control-plane, Go, shell, and secret-scan checks; its workspace job failed specifically at `npm audit` after lint, typechecks, tests, and builds passed. Latest `npm ci` reports **8 dependency advisories (2 moderate, 4 high, 2 critical)**. No audit bypass or dependency changes were introduced during conflict resolution.

## Application identity and unified datasets — 2026-12-05

Locally verified additions include migration `0005`, project-scoped customers, email OTP signup/login/recovery, owner-scoped datasets, administrator controls, and the dashboard signup tester.

| Check | Result |
| --- | --- |
| Full Python suite, including Go integration | **79 passed**, 1 skipped (disposable PostgreSQL URL not configured) |
| Application auth / delivery / migrations focused suite | **18 passed**, including competing OTP consumption on file-backed SQLite, expiry/replay/attempt/send limits, credential-class and owner/project isolation, account revocation, TLS/development-file restrictions, input redaction, composite owner FK enforcement, and legacy-record preservation |
| SDK Vitest | **14 passed** |
| Dashboard Vitest | **17 passed** |
| Playwright browser suite | **6 passed**, including real local application signup → private development mailbox OTP → verified profile → owned record → account disable, without replacing the workspace session |
| SDK/dashboard typechecks, ESLint, Ruff, production builds, workspace checks | Passed |

The preview/test API uses explicit development-file OTP delivery, not a live SMTP provider. Real email delivery is implemented but was not tested against an external SMTP account. PostgreSQL concurrency/load behavior and production delivery/abuse controls remain release gates. No new application runtime dependencies were added; local browser/toolchains remain ignored caches. `npm ci` reported **4 existing dependency advisories (1 moderate, 2 high, 1 critical)** at this check; dependency remediation remains outstanding.

## Analytics and query-plan upgrade — 2026-12-05

Verified locally with Python 3.11, Go 1.23.9, Node 22, and a locally provisioned headless Chromium:

| Check | Result |
| --- | --- |
| Python API/integration/migration/security suite (`pytest -q`) | **62 passed**, 1 skipped (disposable PostgreSQL URL not configured) |
| New analytics API tests | **22 passed**: grouped/ungrouped/empty results, validation, indexed/residual filtering, resource budgets, reader-key and tenant authorization, no-record-scan explanation, overflow, chunking, and index precision boundaries |
| TypeScript SDK Vitest | **13 passed** |
| Dashboard Vitest | **16 passed**, including Insights rendering, regrouping, error display, request cancellation, and demo aggregates |
| Playwright | **5 passed**, including real-API Insights, demo analytics, inherited filters, local-search independence, and a mobile overflow check |
| SDK/dashboard typechecks, ESLint, Ruff, workspace manifest checks, production builds | Passed |
| Live preview | FastAPI on port 8000; Vite on port 5173 with same-origin `/api` proxy |

No new runtime dependencies or migrations were added. Existing pinned npm dependencies reported **3 advisories (2 high, 1 critical)** during `npm ci`; follow-up audit-detail requests did not complete in this environment. Dependency remediation remains a separate release gate. Browser/toolchain downloads used for verification are local ignored cache artifacts, not repository dependencies. PostgreSQL isolation/concurrency and deployment load/failure testing remain unverified here.

## Storage durability upgrade — 2026-12-05

Verified locally with Go 1.23.9 and Python 3.11:

| Check | Result |
| --- | --- |
| Engine `go test -race -count=3 ./...` | Passed, including manifest crash-boundary/failure recovery and shard-layout tests |
| Engine and gateway `go vet ./...` | Passed |
| Gateway `go test -race ./...` | Passed |
| Python `pytest -q` with Go available | **40 passed**, 1 skipped (disposable PostgreSQL URL not configured); includes storage/gateway integration tests |
| Ruff (`app`, `tests`, `alembic`), Go formatting, `git diff --check` | Passed |

Crash-boundary tests reconstruct persisted states deterministically; physical power-loss testing and deployment-filesystem restore drills were not performed. Frontend code/dependencies are unchanged and frontend checks were not rerun for this engine-only upgrade.

## Verified locally during implementation

Verification date: **2026-11-04** (v0.3.0). Local environment: Python 3.11, Node 22 / npm 10, no Go toolchain, no Docker daemon, no PostgreSQL server, no Chromium download access.

| Check | Result |
|---|---|
| Python suite (API, hardening, high-capacity, migrations round-trip, API keys, observability) | **38 passed**, 3 skipped (Go toolchain ×2, PostgreSQL ×1) |
| Ruff lint (`app`, `tests`, `alembic`) | Passed |
| Alembic `upgrade head` → `check` → `downgrade base` → `upgrade head` (SQLite) | Passed; `alembic check` reports no drift vs models |
| ESLint (root workspace), `vue-tsc --noEmit`, client `tsc --noEmit` | Passed |
| SDK tests (`@kestrel/client`) | 11 passed |
| Dashboard Vitest (schema, demo incl. API-key lifecycle, modal) | 10 passed |
| Production builds (client + dashboard Vite/MDX) | Passed |
| `npm ci` + `scripts/check-workspace.mjs` manifest/lockfile consistency | Passed |
| `npm audit` / `pip-audit -r requirements.txt` | 0 known vulnerabilities at verification time |
| `bash -n scripts/*.sh` | Passed |
| Live smoke against `uvicorn` + migrated SQLite | Passed: register/login, project + collection, mint `writer`/`reader` keys, writer writes (201), reader writes denied (403), reader indexed query (200), key-scoped list/revoke (204 → immediate 401), expired key → 401, wrong-`type` JWT → 401, `X-RateLimit-*` headers present on API routes and absent on `/health`, `/metrics` renders `kestrel_build_info{version="0.3.0"}` + normalized paths (`/v1/projects/{id}/api-keys`), oversized body → 413 **with** security headers |

Middleware stack order was verified programmatically: `SecurityHeaders → Metrics → RateLimit → RequestBodyLimit → router`.

## Configured but not executed here

- GitHub Actions: PostgreSQL 16 integration/migration job, Go `engine`/`gateway` `gofmt`/`vet`/`-race` suites, ShellCheck, gitleaks, hosted Playwright browser tests.
- Docker image builds and full Compose startup (no Docker daemon in the workspace).
- Local Chromium/Playwright run (binary download blocked in this sandbox; `scripts/check.sh` skips gracefully).
- TLS ingress and production deployment smoke tests.

These are configured CI/deployment gates, not claimed local results. Run them before release. Dependency audit results are time-sensitive and are not a guarantee of security.

## Still required before production

PostgreSQL concurrency/isolation coverage, identity hardening beyond session + API keys, distributed rate limiting, RLS, audit logging, backup restore drills, storage failure/load tests, migration adoption/rollback exercises, operational alerting, and independent security review. See the roadmap and threat model.
