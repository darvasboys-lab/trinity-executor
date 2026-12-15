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
| 08 | This commit | 200 Python tests passed (12 new), no failures/skips. Node UI DOM fixture, original signal and direct parity, HTTP smoke, compileall PASS. Private page, actual-ledger observations, paired outgoing notifications, failure/retry tracking. Chromium navigation blocked by environment policy; actual browser rendering and private delivery pending. |
| 09 | Pending | Actual timer/deadline/heartbeat, backup and restore, all 30 scenarios and scheduled zero-order DRY_RUN. |
| 10–11 | Not authorized | Explicit per-user CNC approval only after release evidence; MTF remains Phase 11. |

Phase 04 preserved blobs: `strategy.py` 02a94ddaf40e7c88b45fcfd6f90c6f8b8c95e719; `trinity_source.py` a2e08437692b6efe1ce9f007924c2dc5bd2928f6; `test_strategy.py` ee374cf7f8a39912090ac746b503e8d5ec18044c. Original JS blob 008c4372fd945a133d5eef6e7215ec9c190af2ac; original JS test blob 5b1738e78b99c8ee5d5e082d9bb24ae5c4582886. Parity compares actual JS against Python, not another reimplementation. Live installed source and actual UI/Telegram parity remain pending.

## 30-case register

Partial means relevant offline unit/subsystem tests passed, but the full acceptance scenario is not complete. Pending means not yet demonstrated. Do not count pytest parameterizations as completed acceptance cases.

| ID | Phase | State | Evidence / remaining acceptance |
|---|---|---|---|
| A01 | 03/08 | Partial | Dedicated credentials and route identity; stale environment ignored. Owner-facing source-conflict evidence pending. |
| A02 | 03/05 | Partial | Malformed funds and failed identity rejected, no stale funds. Pure sizing independently permits verified SELL with unknown BUY cash; real eligibility and runner pending. |
| A03 | 03/08 | Partial | Encrypted per-user renewal, serialization and simultaneous independent reads. TOTP failure/recovery/restart and one owner event pending. |
| A04 | 08/09 | Partial | Status/plan repeated authenticated refreshes make zero broker calls; UI DOM fixture explicitly tests read-only check only on button. Pending-order polling and deployed browser pending. |
| A07 | 05/06 | Partial | Fresh execution-time ticket recomputation tested, missing/stale/wrong-session quotes denied. Actual broker quote/time semantics pending. |
| A08 | 03/05/06 | Partial | Four exact numeric JSON order tick fixtures and mock HTTP contract pass; real master/acceptance pending. |
| B01 | 06/07 | Partial | ACK with zero fills leaves the isolated existing ledger unchanged; confirmed fills update it once. Scheduled rehearsal pending. |
| B02 | 06/09 | Partial | Lost response, missing lookup then found after restart; one fake placement; scheduled entrypoint rehearsal pending. |
| B03 | 06/09 | Partial | Explicit mock rejection terminal, no repeat; new session eligible; full runner rehearsal pending. |
| C01 | 07 | Partial | Two separate verified personal lots preserved outside strategy ownership/ledger across restart; repeat import idempotent. Actual owner evidence pending. |
| C02 | 07 | Partial | Isolated actual-ledger test closes exactly 28 strategy shares; two personal shares remain in verified normalized broker fixture after restart. Live quantity/ownership evidence pending. |
| C03 | 07 | Partial | Normalized 30 settled, movement -28 yields 2; net 2 is not reduced twice; positive movement not automatically sellable. Real Dhan snapshot semantics pending. |
| C05 | 03/07 | Partial | Valid empty distinguished from unavailable/malformed. Normalized blocked, unsettled, personal and missing evidence tests pass. Actual broker delivery semantics pending. |
| C06 | 06/07 | Partial | Concurrent duplicate allocation, distinct equal fills, actual UserLedger revision conflict, locked ledger, committed-response-lost and restart pass. No broker replay. Scheduled concurrent-process rehearsal pending. |
| D01 | 08/09 | Partial | Existing pairing change does not alter ticket generation, pending delivery cannot follow changed destination; real account pairing and unresolved-order integration pending. |
| D02 | 09 | Pending | Expected runtime process, generation, authenticated readiness. |
| D03 | 06/09 | Partial | Pause/restart open-order cutoff, pause after claim before send tested; actual scheduled runtime pending. |
| D04 | 08/09 | Partial | Stored heartbeat expires at explicit next due time while status HTTP still works; actual runner termination and timers pending. |
| D05 | 06/08 | Partial | Outgoing Telegram mock HTTP and existing pairing; real cutoff callback failure still cancels, restart retries notification only, ambiguous delivery not replayed; live delivery pending. |
| D06 | 06/08 | Partial | Concurrent claims one fake placement; UI uses version-only approval, outgoing-only Telegram (no incoming trade command handler); actual scheduler/button concurrency pending. |
| D07 | 09 | Pending | Actual service-user startup errors and occupied port. |
| D08 | 09 | Partial | Local dependency import and HTTP smoke passed on 3.13.5; exact 3.11 VM runtime pending. |
| D09 | 09 | Pending | Isolated encrypted restore, timer, ownership and pending order reconciliation. |
| T01 | 05/06 | Partial | Durable claim uniqueness, concurrent fake workers, pre/post-submit crash and same-correlation recovery pass; full scheduler rehearsal pending. |
| T02 | 04/07 | Partial | Actual-only source, purchase-close parity; explicit Aman import into existing ledger is idempotent with no Udit change; personal-share cap and missing purchase close tested. Actual account import pending. |
| T03 | 05/06 | Partial | Atomic reservations, reapproval, fresh execution-time recheck and pause tests pass; actual broker cash/ownership inputs pending. |
| T04 | 06/07/08 | Partial | Fake 60/40/10/30 cutoff/restart, cancel timeout/rejection, complete fill/expiry, private callback before cancel; isolated actual ledger records 60 + 10, retains 30; manual completion only after confirmed terminal order; Private message formatting and real cutoff callback with fake Telegram, retry only notification; actual delivery and scheduled rehearsal pending. |
| T05 | 04/06/07 | Partial | Failed BUY new-session preview, no same-day resend and unresolved order commitment; confirmed partial BUY fills accounted separately; open commitments retained and terminal reservation released only after accounting. Scheduled rehearsal pending. |
| T06 | 04/09 | Partial | Window rejection, overdue cutoff after next-morning restart tested; official calendar, IST midnight/year and scheduled proof pending. |
| T07 | 03/06/08 | Partial | Independent fake account cutoff under peer read failure, foreign report rejected, isolated alerts; private pairing and status isolated in tests; actual routes and private Telegram delivery pending. |

## Release evidence (both accounts independently)

All live/staging evidence pending: observed static egress and broker registration, real funds identity, API/market-data permission, DDPI/eDIS, verified import or confirmed empty account, actual session/CSRF checks, 15:10 private ticket and 15:25 alert delivery, several scheduled zero-mutation rehearsals with restart evidence, separate explicit Phase 10 approval. Calendar source/hash, off-VM restore, actual VM runtime, and heartbeat are also pending. Do not infer broker-specific route, exchange acceptance, or trading permission from generic IP echo or local tests.
