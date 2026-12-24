# Application identity, email OTP, and owned datasets

Kestrel now stores your **application customers, verification challenges, profiles, and collection records in the same SQL database**. Relationships connect them without treating every customer as a database administrator.

This feature is for the users of apps you build on Kestrel. Existing workspace registration/login (`/v1/auth/*`) remains separate and unchanged. Workspace registration does not gain OTP automatically. Application accounts cannot create organizations, administer projects, mint API keys, or access another user's records.

## Database relationships

```text
organizations
  └─ projects
       ├─ app_users (unique project + normalized email)
       │    ├─ password_hash (PBKDF2, never plaintext)
       │    ├─ profile (bounded JSON)
       │    ├─ email_verified_at / disabled_at / session_version
       │    ├─ persistent send/guess counters and lockout timestamps
       │    └─ otp_challenges (one current row per user + purpose)
       └─ collections (explicit application-user opt-in)
            └─ records (compressed JSON, nullable app_user_id)
                 └─ secondary field indexes
```

- `app_users` are separate from workspace `users` and `memberships`. The same email can exist in multiple projects without sharing credentials, sessions, or datasets.
- `otp_challenges` stores HMAC-SHA256 **digests**, purpose, expiry, attempt count, and consumption time. It does not store plaintext production OTP codes.
- A composite foreign key `(project_id, app_user_id)` ensures an owned record's user belongs to the same project at the database layer. Ownership is assigned by the server, not client JSON.
- Existing records keep `app_user_id = null` and remain workspace-managed. Enabling a collection never hands those records to customers.
- Disabling a customer retains their records. Deleting a project cascades through application accounts, challenges, and collection data. There is no public account-deletion endpoint yet.
- Profiles and datasets contain application data, not secrets such as payment-card details or service credentials. This is structured JSON storage, not a file/object-storage service.

## First-time setup

### 1. Migrate

Back up the SQL database and stop writers before applying schema changes:

```bash
.venv/bin/python -m alembic upgrade head
```

Migration **0004** adds application users, OTP challenges, opt-in settings, and record ownership. Existing projects and collections default to disabled; existing record payloads remain intact. SQLite migration 0004 rebuilds the records table to add its foreign key, so plan maintenance time and sufficient disk space for a large database.

A downgrade to 0003 deletes application accounts/challenges/settings and removes owner IDs from records. Record payloads survive as workspace records, but ownership and identity are lost. Downgrades are not a backup/restore plan.

### 2. Configure delivery

Production must configure an SMTP service on the API process:

```dotenv
APP_ENV=production
OTP_DELIVERY=smtp
SMTP_HOST=your-smtp-host
SMTP_PORT=587
SMTP_FROM=your-verified-sender-address
SMTP_USERNAME=your-smtp-username
SMTP_PASSWORD=your-smtp-password
SMTP_SSL=false
# Recommended: a separate random secret of at least 32 characters.
# If omitted, OTP HMACs use JWT_SECRET with an OTP-specific message domain.
OTP_SECRET=replace-with-a-separate-random-secret
```

These are configuration examples, **not actual credentials**. Use your deployment secret manager or uncommitted `.env`; never paste credentials into application records or chat. Docker Compose passes these variables through to the API. A self-hosted process must export them in its environment; Python does not automatically read `.env`.

`SMTP_SSL=false` requires STARTTLS with certificate verification; it does not permit plaintext SMTP. `SMTP_SSL=true` uses implicit TLS (normally port 465; set `SMTP_PORT=465` explicitly in Compose). SMTP username/password are optional for a TLS-enabled relay that does not need authentication. Connections have a 10-second timeout.

No SMTP host/from means OTP endpoints return **503**, not a fake success or an OTP in the HTTP response. Delivery failures do not silently fall back to local files. Rotating `OTP_SECRET` invalidates outstanding codes. Rotating `JWT_SECRET` invalidates sessions and, when no separate OTP secret exists, outstanding codes too.

For explicit local testing only:

```bash
export APP_ENV=development
export OTP_DELIVERY=file
```

The local test mailbox is `.kestrel/otp-outbox.ndjson`, created with mode `0600` under the API working directory. It contains plaintext test codes and email addresses. Read it locally as the operator, delete it after testing, and **never expose it through HTTP, static hosting, shared artifacts, or Git**. File delivery is rejected outside `APP_ENV=development`. The normal dashboard/API never fetches this file. Browser tests explicitly enable this mode in `scripts/e2e-api.sh`.

### 3. Enable the project and collections

Open **Application users** in the dashboard as a workspace owner or admin:

1. Enable **Allow project application authentication**.
2. Select which existing collections application users may access.
3. Save settings. The main project Data API must also be enabled.
4. Check delivery status, then use **Test signup & user data** to create a real test customer, verify a code, and save a record as that customer.

The test dialog uses a separate client/token from your workspace session. It clears credentials from tab memory on close. Its explicit revoke button revokes all sessions for the test customer; merely closing the dialog does not revoke an already-issued session. The browser demo can show/change ephemeral settings but cannot pretend to send codes or create verified accounts.

## Authentication flows

All public paths begin `/v1/app/{project_id}`. Do not send a workspace session or project API key to these routes. Signup/login/code request are public but rate-limited; profile and data routes require the application bearer token.

### Signup

1. `POST /auth/signup` with `{"email":"customer@example.com"}`.
2. Receive **202** with `challenge_id`, `expires_in: 600`, and a generic eligibility message. No token or OTP is returned. An eligible unverified account is pending with **no password set**.
3. Deliver the code through SMTP, or read the local test mailbox in explicit development mode.
4. `POST /auth/otp/verify`:

```json
{
  "challenge_id": "the-opaque-id-from-step-2",
  "code": "the-six-digit-email-code",
  "password": "a-unique-application-password-at-least-12-characters",
  "profile": {"display_name":"Customer","preferences":{"theme":"dark"}}
}
```

The code placeholder above must be replaced by six ASCII digits. On success, the API sets the password hash/profile, marks the email verified, consumes the challenge, and returns an application session plus safe user metadata. Choosing the password **after** mailbox verification avoids pre-registration account hijacking by someone who knows another person's email.

Existing verified or disabled accounts receive the same generic signup receipt shape but no new signup email. Use login/reset for existing accounts. Generic receipt bodies reduce direct enumeration, but status, cooldown, and timing differences are not a guarantee of account-existence privacy.

### Password + OTP login

1. `POST /auth/login` with `{"email":"customer@example.com","password":"the-password"}`.
2. A correct password on an eligible account produces a fresh **202** email challenge, not a session. Incorrect credentials return generic **401**.
3. `POST /auth/otp/verify` with `challenge_id` and `code`; do not supply a new password for login. A successful code check issues the session.

### Resend and password reset

`POST /auth/otp/request` accepts email and `purpose: "signup" | "password_reset"`.

- Signup resend replaces the previous signup challenge after the cooldown.
- Password reset sends a challenge only for an existing verified, enabled customer. Unknown/ineligible emails receive a generic receipt without a usable challenge.
- Verify a reset challenge with a **new password** (12–128 characters). All old application sessions and all outstanding challenges for that customer are invalidated. A fresh session is returned.
- To resend a login code, repeat `/auth/login` with the password; arbitrary email-only callers cannot request login challenges.

### Sessions and revocation

Application JWTs expire after 15 minutes and carry `type=app_access`, a project audience, a user subject, and a database-backed session version. Workspace JWTs and API keys are not interchangeable with these tokens. Every protected request checks current project enablement, account verification, disabled state, and session version.

`POST /auth/logout` with an application token revokes **all** sessions and pending codes for that customer, not just the current tab. Password reset and admin account-state changes do the same. Enabling a disabled account does not restore old tokens. Disabling project auth blocks access without deleting users, but re-enabling it can make an otherwise-valid unexpired token usable again.

Store application tokens in memory and use HTTPS. SDK requests omit cookies; the app does not implement refresh tokens, server-managed cookies, SMS OTP, social login, recovery codes, TOTP, or WebAuthn. Email OTP is not phishing-resistant MFA. Workspace administrator authentication hardening is a separate concern.

## Profiles and datasets

`GET /me` returns the current application user's safe profile metadata. `PATCH /me` replaces `profile` with a JSON object containing at most 64 top-level keys and 16 KiB of serialized data. Customers cannot change their email, verification status, disabled state, or permissions through this endpoint.

For an opted-in collection:

| Method | Path | Behavior |
| --- | --- | --- |
| GET | `/data/{collection}?limit=50&after={record_id}` | Returns `{records, next_cursor}` for the authenticated owner only. Limit 1–1,000; cursor must belong to the same owner/collection. |
| POST | `/data/{collection}` | Validates `{data: {...}}` against the existing schema, assigns ownership server-side, compresses payloads, and builds the same secondary indexes as workspace writes. |
| PATCH | `/data/{collection}/{record_id}` | Merges validated data into an owned record, preserving its owner and updating indexes. |
| DELETE | `/data/{collection}/{record_id}` | Deletes only an owned record and its dependent index rows. |

A record ID from another owner returns 404 for writes; a foreign pagination cursor returns 422. A non-opted-in collection returns 404. Workspace administrators still have their existing project-wide record access. The **Owner** column in Data explorer, workspace query responses, and NDJSON exports expose `app_user_id` so administrators can inspect the relationship. Import does not trust exported owner IDs or automatically recreate users/credentials; a full database backup is required to restore identity relationships.

These routes do not expose customer-controlled SQL, arbitrary owner reassignment, cross-user queries, or bulk application-user writes. Project-scoped reader/writer API keys retain their existing project-wide data authority but cannot administer application accounts or impersonate a customer session.

## Administrator API

These endpoints require an interactive workspace owner/admin session, not an application token or API key:

| Method | Path | Purpose |
| --- | --- | --- |
| GET | `/v1/projects/{project_id}/app-auth` | Opt-in settings, delivery mode, user/verification/disable counts, owned-record count, and OTP policy. |
| PATCH | `/v1/projects/{project_id}/app-auth` | Full replacement of `{enabled, enabled_collections}`; unknown collection names are rejected. |
| GET | `/v1/projects/{project_id}/app-users?limit=50&after={user_id}` | Safe customer metadata with `next_cursor`, never password hashes, OTP digests, or session tokens. |
| PATCH | `/v1/projects/{project_id}/app-users/{user_id}` | `{disabled: true | false}`; revokes prior sessions/challenges and retains data. |

## TypeScript client example

Use two separate client instances for the two credential classes:

```ts
import { KestrelClient } from '@kestrel/client';

const admin = new KestrelClient({ token: workspaceAccessToken });
await admin.setApplicationAuth(projectId, {
  enabled: true,
  enabled_collections: ['notes'],
});

const app = new KestrelClient();
const receipt = await app.applicationSignup(projectId, customerEmail);
// Prompt the customer for their emailed code and chosen password.
const session = await app.verifyApplicationOtp(projectId, {
  challenge_id: receipt.challenge_id,
  code: enteredCode,
  password: chosenPassword,
  profile: { display_name: enteredName },
});
app.setToken(session.access_token);
await app.createOwnedRecord(projectId, 'notes', { title: 'My private note' });
const page = await app.listOwnedRecords(projectId, 'notes', { limit: 50 });
await app.updateApplicationProfile(projectId, { display_name: 'New name' });
await app.logoutApplication(projectId);
app.clearToken();
```

Other methods include `applicationLogin`, `requestApplicationOtp`, `getApplicationProfile`, `updateOwnedRecord`, `deleteOwnedRecord`, `listApplicationUsers`, and `setApplicationUserDisabled`. Tokens are not automatically installed after verification: the caller must deliberately choose the application client.

## Security and operational limits

- Cryptographically random six-digit OTPs; 10-minute expiry; at most five submitted guesses per challenge; single successful consumption. Correct signup/reset codes submitted without the required password also consume an attempt.
- 60-second resend cooldown and five sent emails per account per one-hour account window shared across purposes. The window starts on its first send and resets after an hour; it is not a sliding-window limiter. Old same-purpose challenges are replaced, not accumulated.
- Five wrong password attempts lock password login for 15 minutes. Email password recovery remains available within its send limits.
- All `/v1/app/*/auth/*` routes use the existing strict per-IP authentication rate tier. Account quotas/attempts live in SQL; the per-IP limiter is still process-local and should be supplemented by a trusted edge/distributed limiter and signup abuse controls before exposing public signup at scale.
- A per-account database write lock serializes issue/verify and guess counters. Tests cover competing OTP consumption on SQLite. No claim is made of audited PostgreSQL concurrency coverage here.
- Email delivery is synchronous while the account transaction is open. Delivery failure rolls back pending state and send quotas; a successful send followed by a failed DB commit can produce an unusable email. SQLite permits one writer at a time, so slow SMTP can stall other writes. A durable delivery outbox/worker is a future reliability improvement, not silently assumed.
- Password/code validation errors on application endpoints omit echoed input values. Do not enable body logging at proxies or application observability layers. Protect full database backups, SMTP credentials, JWT/OTP secrets, and any development mailbox.
- Account signup requires consented email use. Add CAPTCHA/abuse monitoring, email-domain policy, provider delivery monitoring, quotas, retention/deletion workflows, and independent security review for a production service. Pending accounts are not automatically purged; schedule an operator-reviewed retention job for stale unverified users and expired challenges.
- Request authorization does not cancel an already-authorized in-flight write when an admin disables an account concurrently. Use deployment-level access controls and stronger transaction policies where required.
- This is one SQL-backed identity/data plane. It does not replicate customer identity or owner metadata into the experimental Go LSM gateway. Do not mix those data paths expecting automatic synchronization.

## Verification

```bash
.venv/bin/python -m pytest -q tests/test_application_auth.py tests/test_otp_delivery.py tests/test_migrations.py
npm run test
npm run typecheck
npm run build
npm run test:e2e
```

Coverage includes secret non-disclosure, signup/login/reset, expired/reused/over-guessed codes, resend/send budgets, persistent password lockout, cross-user/project isolation, credential-class separation, disabling, project cascades, record ownership, competing code consumption, mandatory TLS/file-mode restrictions, migration round trips, and preserving legacy record payloads. Browser tests exercise a real local signup → development mailbox OTP → verified customer → owned record → disable flow without replacing the workspace session. Production SMTP deliverability, PostgreSQL race/load testing, and security review remain deployment gates.
