# Local verification

The baseline below was recorded on 2026-10-11. See the
[latest verification](#verification-on-2026-12-22) for the updated deployment.

The local Docker deployment was exercised with real PostgreSQL, S3 storage,
Dex OIDC and ClamAV. The browser uses the same authenticated API and direct
storage transfers as the HTTP integration tests.

## Automated checks

**43 tests passed in the October baseline.**

| Suite | Passed | Evidence covered |
|---|---:|---|
| API integration | 8 | All 29 documented operations; response schemas, media types and formats; authorization, versions, sharing, trash, limits and logout |
| Security invariants | 4 | Real identity refresh and failure, persistent revocation, append-only audit, encrypted share replay |
| Analytics and instrumentation | 3 | Access boundaries, mature cohort arithmetic, deduplication and bounded metric labels |
| Chromium journeys | 5 | Real sign-in, multipart transfers, downloads, version restoration, sharing, admin views, keyboard controls and mobile layout |
| Storage unit checks | 10 | Bounded scanning, explicit clean results, checksum rejection, multipart manifests and signed byte limits |
| Worker fault integration | 11 | Scanner outage and admin retry, lease fencing, interrupted completion/purge, quota races, expiry and the 20-session limit |
| Backup integrity | 2 | Streaming archive round-trip and rejection of altered ciphertext before parsing |

The fault suite passed in 378.37 seconds. It includes waiting through an actual
60-second download capability expiry. Test fixtures restore policies and worker
availability; the capacity test expires and cleans only its own sessions.

The final API suite passed in 15.18 seconds. Its coverage artifact contains all
29 operations from `FileFlow_OpenAPI.yaml`, with none missing. Search isolation
checks allow existing grants to other test files while asserting that the new,
unshared file remains invisible.

## File-size and memory boundary

An exact 2 GiB transfer exposed ClamAV's hard ceiling: the upload completed, but
the antivirus rejected it and FileFlow kept it quarantined. The API, browser
and contract now cap new uploads at **2,147,483,645 bytes (2 GiB minus 3 bytes)**,
matching the [pinned engine's limit](https://github.com/Cisco-Talos/clamav/blob/clamav-1.5.4/libclamav/others.c#L628-L642).

The supported maximum passed the complete flow:

- 256 multipart parts; upload took 70.25 seconds, including rate-limit waits.
- Real antivirus scan returned clean on its first attempt.
- Streamed download matched both the byte count and SHA-256.
- Trash, retention expiry and physical purge completed through the real worker.
- Total test duration, including scan, download and cleanup: 236.71 seconds.

Sampled peak aggregate container memory was **1.85 GiB**, including monitoring.
The worker peaked at 76 MiB and antivirus at 1.26 GiB. The host test client peaked
at 323 MiB. Samples are observations, not a proof of every instantaneous peak;
Docker memory caps remain enforced.

## Performance, monitoring and recovery

A burst of 50 concurrent metadata requests through the proxy, using two
accounts, returned 50 successful responses. p95 was **406.56 ms**, mean 293.07 ms.
This is one local burst, not a sustained 50-person production load test.

Prometheus reported all four scrape targets up. `promtool check rules` accepted
all ten alert rules. No external notification receiver is configured.

The installed `fileflow-backup.timer` schedules recovery sets every 12 hours.
Its service completed a real encrypted backup successfully, with a 135 MiB
memory peak. An isolated restore recovered **47 objects and 36 active files**,
verified checksums and database references, and removed its temporary database
and bucket. The drill took **4.21 seconds**. Concurrent backup creation was also
confirmed to fail before entering a maintenance window.

Generated credentials were absent from tracked files and the inspected recent
service logs. Private configuration, credentials, backup keys and test reports
are excluded from Git.

## Reproduction and scope

Commands and account roles are in [Local development](LOCAL_DEVELOPMENT.md).
Generated evidence on this machine includes:

- `.local/api-results.xml`, `.local/unit-results.xml`, `.local/api-coverage.json`
- `.local/large-upload-supported-boundary.json` and `.local/large-upload-2gib-rejected.json`
- `.local/metadata-load.json`, `.local/backup-status.json`, `.local/restore-drill.json`
- `.local/browser-desktop.png`, `.local/browser-mobile.png`, `.local/secret-check.json`

The local profile uses loopback HTTP and five test identities. Live volumes
are not configured with disk encryption or KMS; recovery archives are encrypted.
The full Firefox/Edge version matrix, 200-employee workload, monthly uptime and
off-host disaster recovery targets remain outside these local measurements.

## Verification on 2026-12-11

FileFlow ran on an isolated Docker Desktop/WSL stack with PostgreSQL, MinIO,
Dex, ClamAV and the repository's monitoring overlay. The
[SRS checklist](FileFlow_SRS.md#завдання-3--додаткові-моделі) links all six
model deliverables.

### Regression tests

The follow-up passed **36 regression tests** after the fixes. The 31 Linux
tests exercised **all 29 documented OpenAPI operations** and covered concurrent
OIDC refresh, search authorization, download-link expiry and the transition to
purge. All five Chromium journeys passed.

The retention policy specifies the effect confirmed by the audit. Purge
removes the stored bytes and retains the file and version metadata in
PostgreSQL. [Data retention policy](FileFlow_SRS/07-data-model.md#6-класифікація-та-data-retention-policy).

### Metadata latency

Each burst issued 50 concurrent requests through nginx, using two authenticated
test accounts. All 200 requests succeeded and each burst met the **700 ms p95**
target. The API used its configured 3-CPU limit and initialized its database pool
before serving requests.

| Run | Workload | p95 |
|---|---|---:|
| 1 | Browse after startup | 648.86 ms |
| 2 | Browse | 549.03 ms |
| 3 | Browse | 538.52 ms |
| 4 | 25 browse and 25 search requests | 579.92 ms |

Run `tests/metadata_load.py` to repeat a browse burst. The mixed run sent
workspace item requests and filename searches together. These observations
cover local request bursts. Sustained workload is a separate verification
target.

### Monitoring and alerting

All four Prometheus scrape targets were up. Prometheus validated all 10 rules.
The A06 regression test verified the 80% threshold, the 10-minute hold, byte
and inode pressure on writable filesystems, and the exclusion of read-only
and temporary filesystems. A06 stayed inactive during the live check while
Prometheus observed 52 read-only filesystem series.

Run `promtool test rules infra/monitoring/alerts.test.yml` to repeat the
[alert regression](../infra/monitoring/alerts.test.yml). The local
`.local/verified-*` reports contain the per-run timings, test results and API
coverage.

## Verification on 2026-12-12

An isolated Compose deployment started with an empty PostgreSQL volume, new
test credentials and the monitoring overlay. The application image was rebuilt
and the existing local MinIO image reused. Migration exited with code 0.

All **46 tests** passed across two runs. The worker fault suite ran separately
because it stops the background worker. The other 35 tests ran together,
including all five Chromium journeys and the 29 operations documented at the time.

- B01 counted the upload and the recipient opening a link in the file's
  workspace. Neither event contributed to the recipient's other workspace.
  This correction applies to new events. Historical events were not rewritten.
- PostgreSQL rejected UPDATE, DELETE and TRUNCATE on the audit log under the
  application role. Each operation was tested inside a rollback-only transaction.
- With 118 of 120 requests consumed in the test owner's minute window, the
  browser suite waited for a fresh window. Both affected journeys passed.
- All ten Task 3 diagrams rendered in Chromium. Prometheus accepted all ten
  rules. Synthetic inputs exercised their firing conditions.

The standard 50-request browse burst with two accounts returned 50 successful
responses with p95 of 275.72 ms. A separate burst used 50 distinct Dex accounts
with viewer access, one request each, split evenly between browse and search.
All 50 succeeded with p95 of 225.87 ms. Both measurements cover short local
bursts and exclude sign-in time.

The [repeatable metadata checks](LOCAL_DEVELOPMENT.md#metadata-load) also
passed on 2026-12-12. The default run returned 50 successful browse responses
with p95 of **377.44 ms**. Running `.venv/bin/python tests/metadata_load.py --mixed`
in an isolated project returned **50 of 50** successful responses with p95 of
**266.81 ms**. Each of the 50 viewers made one timed request. All 25 browse
and 25 search responses contained the 25 synthetic records.

The maximum supported file (2,147,483,645 bytes in 256 parts) passed the
ClamAV scan on the first attempt. The streamed download matched the original
size and SHA-256. The worker purged the test file. This run took 270.97 seconds.
Memory data was unavailable for that run because the sampler assumed a fixed
project name. After switching to Compose statistics, a separate 16,777,217-byte
transfer captured eight samples across all 11 running containers.

The encrypted backup restored 23 objects and 17 active files in 3.02 seconds
in a separate database and bucket. Checksums and database references matched.
After recovery, all four Prometheus targets were up. A04 cleared when the
simulated scanner failure left its 15-minute observation window.

### Contract update on 2026-12-12

The updated OpenAPI 3.0.3 document (contract version 1.1.0) covers **35
operations** under `/api/v1`. The six additions document existing behavior
for the user directory, shared files, administrative workspaces, failed jobs,
job retries and analytics. The Markdown endpoint table, FastAPI routes and
OpenAPI method/path pairs agree.

In a separate isolated deployment, **36 tests passed** across all non-worker
suites and the scanner failure and retry scenario. The HTTP tests validated
responses for **35 of 35 operations** against the updated contract. This
measures operation coverage. It does not cover every possible error response.
The earlier 46-test run above used the previous contract.

Swagger Parser validated the specification. The Markdown JSON examples passed
schema validation, all 102 internal links resolved, and Chromium rendered all
20 Mermaid diagrams across the base specification and Task 3.

## Verification on 2026-12-22

**All 63 distinct tests passed across runs after the fixes.** The combined
process stopped at the execution time limit after 60 passes. The remaining
three worker tests passed together in 231.18 seconds, including the 60-second
signed URL expiry, the 20-upload limit and stale signature handling.
A separate rerun of all 51 non-worker tests included six Chromium journeys
and additional assertions for owner policy access and folder creation without
an idempotency key. Together with the two scanner scenarios on the same
deployment, the HTTP checks covered 35 of 35 documented operations.
The test helper still emits a deprecation warning for `jsonschema.RefResolver`.

The isolated Compose deployment used separate database, object storage and
ClamAV volumes. The migration ran against the earlier schema and could be
repeated on a populated database.

### Analytics, scanning and monitoring

Before the session fix, the 43 tests outside the worker suite passed, including five Chromium journeys.
The dashboard also fit 390 px and 1360 px viewports without horizontal scrolling.
A synthetic cohort spanning the Kyiv daylight saving transition gave 10 weekly
and 20 monthly active employees. Six of 12 employees returned the following
week. Both ratios were 50%. The test rolled back the cohort. A fresh deployment
leaves ratios unavailable until it has enough completed days or weeks.

The initial worker run passed 11 of 12 tests. The remaining test exposed a
clock read before the ClamAV VERSION response at the 48-hour cutoff. After the
fix, the stale database blocked publication and download. A retry with fresh
signatures made the file available. A unit test also covers crossing the cutoff
while waiting for VERSION. Both scanner scenarios passed on a targeted rerun.

Prometheus reported four healthy targets. `promtool` validated 17 rules and
passed the rule tests. Both Alertmanager configurations passed `amtool`.
The optional webhook delivered firing and resolved notifications to a local
HTTP receiver, which returned 200 for each. External paging, host-loss
detection and a full month of availability were outside this check.

An encrypted backup from the separate browser demonstration restored four
objects for three active files in 2.32 seconds. The drill used a temporary
database and bucket. The 23 objects and 17 files on slide 17 refer to the
December 12 drill.

### Session revalidation and contract checks

A subsequent combined run passed 52 of 55 tests. Three worker scenarios
received 503 when FileFlow tried to refresh an older login after the browser
suite had signed in with the same account. All three passed separately.
Two browser contexts reproduced the issue independently of the worker.

The local Dex client replaces the earlier refresh grant on a second login.
FileFlow now commits revocation of the rejected session and clears its
encrypted token before returning 401. The browser test advances only the
identity-check timestamps in the test database. It verifies the sign-in
screen in the older browser, continued access in the newer one and successful
sign-in again. Separate unit tests exercise provider failures and invalid
grants. API test modules obtain independent logins.

The version in FastAPI and the published contract is 1.1.0. All 35 method and
path pairs match after normalizing path variable names. The query parameter
names, required flags and defaults also match. All 94 fields in the overview
and 102 fields in the ER diagrams were checked against PostgreSQL across
16 domain tables. Chromium rendered all 21 Mermaid diagrams. The 22 slides
and speaker notes were checked, including the QR destination in both formats.
