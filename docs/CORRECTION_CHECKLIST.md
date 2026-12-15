# Unified handover — correction and regression checklist

Handover: 2026-12-14 IST. Supersedes earlier regression scope. Preserve Phase 00, the four operational checks, CNC-first, original 12-module architecture and completed Phase 04. No production deployment, account change or live order authorized. No production paper portfolio. Phase 09 DRY_RUN is a verification-only path, with fake inputs/broker, no broker mutations, no actionable approvals, no simulated ledger fills and no rehearsal-ticket promotion.

## Checkpoints and evidence

| Phase | Checkpoint | Result / remaining work |
|---|---|---|
| 02 | `b5e9167` | Local historical checkpoint; actual HTTPS sessions/CSRF/identity on VM pending. |
| 03 | `ced00e5`, `76a7316` | Historical checkpoint; user-reported 65 Python 3.11.18 tests. |
| 04 | `3662057` | User-reported 88 Python 3.11.18 tests; preserve source. |
| 03 correction / 04 parity | `e2644ac` | Local 106 passed on Python 3.13.5; Node v22.16.0 original signal test PASS; five direct Python/JS cases included; HTTP smoke PASS. No production calls. Python 3.11.18 retest pending (not installed in this environment). |
| 05 sizing core | `190df37` | 121 tests passed locally (15 new), original Node signal and HTTP smoke PASS. Pure ticket preview: actual equity, eligible cash, fees, in-batch reservations, ownership cap, quote age and exact tick/terms digest. Durable cross-worker reservations, approval persistence, production inputs and Python 3.11 VM retest pending. |
| 05 completion | `18477cd` | 132 tests passed, zero skips, original Node signal and HTTP smoke PASS, Python 3.13.5; 11 new durable ticket, API and read-only quote integration tests. Actual live broker inputs/ownership and Python 3.11 VM verification pending. |
| 06 | `0ece865` | Offline source milestone: 161 tests passed (29 new), zero skips/failures; Node original and direct parity, HTTP smoke, compileall PASS. Durable claim, mock HTTP mutation contract, correlation reconciliation, fill dedup, cutoff/alerts and late fills. Live broker adapter and scheduled rehearsal pending; Phase 07 adds offline actual ledger integration. |
| 07 | `5a2bd1c` | 188 tests passed (27 new), zero failures/skips, Python 3.13.5. Actual baseline ledger API exercised using verified source excerpts in temporary SQLite; original Node test, direct parity, HTTP smoke and compileall PASS. One-time verified import, personal-share allocation, actual fill sync, fee amendment, conflict/lock/restart and reservation release. Actual broker inputs and production VM remain pending. |
| 08 | `f66fb79` | 200 Python tests passed (12 new), no failures/skips. Node UI DOM fixture, original signal and direct parity, HTTP smoke, compileall PASS. Private page, actual-ledger observations, paired outgoing notifications, failure/retry tracking. Chromium navigation blocked by environment policy; actual browser rendering and private delivery pending. |
| 09 | `ba56cd9` | Offline source: 218 passed (18 new), zero skips/failures on Python 3.13.5. Three simulated-clock rehearsal sessions, no-signal, network denial, restart and encrypted restore; original JS, direct parity, UI fixture, HTTP smoke, compileall and systemd calendar syntax PASS. All 30 cases have offline coverage, none fully accepted for release. Actual VM sessions, official calendar, private delivery and off-VM restore remain pending. |
| 10–11 | Not authorized | Explicit per-user CNC approval only after release evidence; MTF remains Phase 11. |

Phase 04 preserved blobs: `strategy.py` 02a94ddaf40e7c88b45fcfd6f90c6f8b8c95e719; `trinity_source.py` a2e08437692b6efe1ce9f007924c2dc5bd2928f6; `test_strategy.py` ee374cf7f8a39912090ac746b503e8d5ec18044c. Original JS blob 008c4372fd945a133d5eef6e7215ec9c190af2ac; original JS test blob 5b1738e78b99c8ee5d5e082d9bb24ae5c4582886. Parity compares actual JS against Python, not another reimplementation. Live installed source and actual UI/Telegram parity remain pending.

## 30-case register

Partial means relevant offline unit/subsystem tests passed, but the full acceptance scenario is not complete. Pending means not yet demonstrated. Do not count pytest parameterizations as completed acceptance cases.

| ID | Phase | State | Evidence / remaining acceptance |
|---|---|---|---|
| A01 | 03/08 | Partial | Dedicated credentials and route identity; stale environment ignored. Owner-facing source-conflict evidence pending. |
| A02 | 03/05 | Partial | Malformed funds after successful token issuance preserves new token and reports funds unknown; failed identity rejected, no stale funds. Pure sizing independently permits verified SELL with unknown BUY cash; real eligibility and runner pending. |
| A03 | 03/08 | Partial | Encrypted per-user renewal, serialization and simultaneous independent reads. Invalid TOTP then successful renewal after reopening, funds verified and one private fake recovery event tested; scheduled production notification pending. |
| A04 | 08/09 | Partial | Status/plan repeated authenticated refreshes make zero broker calls; UI DOM fixture explicitly tests read-only check only on button. Pending-order polling and deployed browser pending. |
| A07 | 05/06 | Partial | Fresh execution-time ticket recomputation tested, missing/stale/wrong-session quotes denied. Actual broker quote/time semantics pending. |
| A08 | 03/05/06 | Partial | Four exact numeric JSON order tick fixtures and mock HTTP contract pass; real master/acceptance pending. |
| B01 | 06/07 | Partial | ACK with zero fills leaves the isolated existing ledger unchanged; confirmed fills update it once. Simulated scheduler rehearsal passed; actual scheduled rehearsal pending. |
| B02 | 06/09 | Partial | Lost response, missing lookup then found after restart; one fake placement; scheduled entrypoint rehearsal pending. |
| B03 | 06/09 | Partial | Explicit mock rejection terminal, no repeat; new session eligible; full runner rehearsal pending. |
| C01 | 07 | Partial | Two separate verified personal lots preserved outside strategy ownership/ledger across restart; repeat import idempotent. Actual owner evidence pending. |
| C02 | 07 | Partial | Isolated actual-ledger test closes exactly 28 strategy shares; two personal shares remain in verified normalized broker fixture after restart. Live quantity/ownership evidence pending. |
| C03 | 07 | Partial | Normalized 30 settled, movement -28 yields 2; net 2 is not reduced twice; positive movement not automatically sellable. Real Dhan snapshot semantics pending. |
| C05 | 03/07 | Partial | Valid empty distinguished from unavailable/malformed. Normalized blocked, unsettled, personal and missing evidence tests pass. Actual broker delivery semantics pending. |
| C06 | 06/07 | Partial | Concurrent duplicate allocation, distinct equal fills, actual UserLedger revision conflict, locked ledger, committed-response-lost and restart pass. No broker replay. Actual scheduled concurrent-process rehearsal pending. |
| D01 | 08/09 | Partial | Existing pairing change does not alter ticket generation, pending delivery cannot follow changed destination; real account pairing and unresolved-order integration pending. |
| D02 | 09 | Partial | Versioned HTTP liveness is distinct from authenticated readiness: unconfigured service returns 503 for status. Actual process/generation and nginx readiness pending. |
| D03 | 06/09 | Partial | Pause/restart open-order cutoff, pause after claim before send tested; actual scheduled runtime pending. |
| D04 | 08/09 | Partial | Stored heartbeat expires at explicit next due time while status HTTP still works; actual runner termination and timers pending. |
| D05 | 06/08 | Partial | Outgoing Telegram mock HTTP and existing pairing; real cutoff callback failure still cancels, restart retries notification only, ambiguous delivery not replayed; live delivery pending. |
| D06 | 06/08 | Partial | Concurrent claims one fake placement; UI uses version-only approval, outgoing-only Telegram (no incoming trade command handler); actual scheduler/button concurrency pending. |
| D07 | 09 | Partial | Real local Uvicorn occupied-port startup exits nonzero; missing configuration denies authenticated status. Actual VM service-user checks pending. |
| D08 | 09 | Partial | Local dependency import and HTTP smoke passed on 3.13.5; exact 3.11 VM runtime pending. |
| D09 | 09 | Partial | AES-GCM SQLite snapshot/restore into fresh isolation, matching credentials key, Paused and pending journal, two ledger fixture DBs, wrong-key/tamper rejection, no overwrite. Off-VM restore, actual runtime and broker reconciliation pending. |
| T01 | 05/06 | Partial | Durable claim uniqueness, concurrent fake workers, pre/post-submit crash and same-correlation recovery pass; simulated scheduler tick with durable fixture receipts passed; actual scheduled rehearsal pending. |
| T02 | 04/07 | Partial | Actual-only source, purchase-close parity; explicit Aman import into existing ledger is idempotent with no Udit change; personal-share cap and missing purchase close tested. Actual account import pending. |
| T03 | 05/06 | Partial | Atomic reservations, reapproval, fresh execution-time recheck and pause tests pass; actual broker cash/ownership inputs pending. |
| T04 | 06/07/08 | Partial | Fake 60/40/10/30 cutoff/restart, cancel timeout/rejection, complete fill/expiry, private callback before cancel; isolated actual ledger records 60 + 10, retains 30; manual completion only after confirmed terminal order; Private message formatting and real cutoff callback with fake Telegram, retry only notification; actual delivery and scheduled rehearsal pending. |
| T05 | 04/06/07 | Partial | Failed BUY new-session preview, no same-day resend and unresolved order commitment; confirmed partial BUY fills accounted separately; open commitments retained and terminal reservation released only after accounting. Simulated scheduler rehearsal passed; actual scheduled rehearsal pending. |
| T06 | 04/09 | Partial | Window rejection, overdue cutoff after next-morning restart tested; IST midnight/year, holiday/missing calendar and cutoff despite missing data tested; official calendar and actual scheduled proof pending. |
| T07 | 03/06/08 | Partial | Independent fake account cutoff under peer read failure, foreign report rejected, isolated alerts; private pairing and status isolated in tests; actual routes and private Telegram delivery pending. |

## Release evidence (both accounts independently)

All live/staging evidence pending: observed static egress and broker registration, real funds identity, API/market-data permission, DDPI/eDIS, verified import or confirmed empty account, actual session/CSRF checks, 15:10 private ticket and 15:25 alert delivery, several scheduled zero-mutation rehearsals with restart evidence, separate explicit Phase 10 approval. Calendar source/hash, off-VM restore, actual VM runtime, and heartbeat are also pending. Do not infer broker-specific route, exchange acceptance, or trading permission from generic IP echo or local tests.

### Phase 09 release boundary

NSE Closing Auction Session 2.0 rules effective 7 December 2026 require current symbol-specific trading and cancellation eligibility verification with the exchange and Dhan; the frozen timetable remains unchanged in offline code. Source: https://www.nseindia.com/static/trade/continuous-markets-FAQs and https://www.nseindia.com/static/products-services/closing-auction-session. No official 2027 regular-session calendar was verified; no guessed production file or source hash. The rehearsal uses synthetic sanitized inputs, not authenticated recorded broker observations. The service/timer examples are not installed. No approval for Phase 10 may be requested until remaining staging evidence and all 30 acceptance scenarios are completed.


### Independent Phase 01–09 re-audit

At `ba56cd9`, a fresh local run passed 218/218, but seven additional isolated fault-injection probes reproduced defects R01–R07. See [PHASE_01_09_AUDIT.md](PHASE_01_09_AUDIT.md) for exact source locations, observations and required corrections. T01/T03/T04/T07, D03/D05 and the related execution/ownership cases remain partial; no release acceptance status is upgraded. Correct the defects and add regression tests before scheduled staging acceptance. Phase 10 remains locked. Documentation-only audit checkpoint; no runtime changes.


### Corrections A–D following independent audit

See [PHASE_01_09_CORRECTIONS.md](PHASE_01_09_CORRECTIONS.md). This corrective commit closes R01–R07 at the offline targeted-regression level, implements the approved 5-second **fetch receipt** freshness and 2% manual approval envelope, fixes broker status observation and route aliases, and adds reviewed recorded-input replay. Full suite **232 passed** on Python 3.13.5, zero failures/skips; original JS, five parity cases, UI fixture, HTTP smoke and compileall pass. All 30 scenarios remain partial until VM evidence and actual scheduled zero-order rehearsals are accepted. Phase 10 locked. No production changes.


### Independent G01–G12 code audit correction

Baseline `560859f`; findings originally from `4adc18b`. See [G01_G12_AUDIT_FIXES.md](G01_G12_AUDIT_FIXES.md) for the full per-defect implementation, source-level regression evidence, operator CLI contract and outstanding staging requirements. Local Python 3.13.5 **267 passed (35 new), zero failures or skips**; original Node signal, five direct Python/JS parity tests, UI fixture, HTTP smoke and compilation PASS. All twelve G cases addressed at the source/offline level; G12 immediate zero-fill release was already present and now has targeted coverage and legacy cleanup. Both normal and authenticated proxy scheme selection, account-bound profile reads independent of cash, token approval continuity and fee estimation tested with fixtures. Actual VM and Dhan/Telegram evidence remain outstanding. Production scheduler CLI has an explicit pre-live lock on execute/cutoff, not a live mutation adapter; normalized input collector and timers require staging. No production deployment, account change or actual broker mutation. All 30 original scenarios retain partial coverage, zero release acceptance. Phase 10 stays locked.


### Phase 09 final offline development

Baseline `79a5849`; see [PHASE_09_COMPLETION.md](PHASE_09_COMPLETION.md). Full evidence runner on Python 3.13.5 passed **277/277** tests, all 30 mapped offline case families and all 19 R/G correction families. Missing/failing/skipped evidence is rejected. Original JS, direct parity, UI fixture, HTTP smoke, timer-expression and compilation checks pass. Added read-only preflight for installed paths/schema and reviewed calendar hashes, historical recorded-input replay and separately bound private-delivery rehearsal. Mock receipts cannot be promoted to private delivery evidence. Phase 04 hashes and 12-module architecture preserved. Actual Python 3.11.18, real broker inputs/routes, scheduled private rehearsal, official calendar, browser and off-VM restoration remain unverified. All 30 cases remain partial for integrated release acceptance; 0/30 final accepted. Phase 10 locked. No production deployment or real orders.

### Pre-staging Commit A

See [PRESTAGING_COMMIT_A.md](PRESTAGING_COMMIT_A.md). BUY +2% LIMIT with tick/circuit handling, SELL MARKET, private HTML cards and UI. 291 Python tests passed, zero failures/skips, UI fixture, original signal, compileall and HTTP smoke passed. Offline only; Phase 10 locked and all 30 release acceptances pending.

### Pre-staging Commit B — visible scope only

See [PRESTAGING_COMMIT_B.md](PRESTAGING_COMMIT_B.md). Read-only cash cap, account-bound snapshots, endpoint allowlist, and per-account authorization evidence with unconditional Phase 09 lock. 303 tests passed, UI fixture, compileall, original parity and HTTP smoke passed. The supplied specification was truncated; live adapter/deploy pack remain pending. No real orders or production deployment.
