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
| 05 completion | This commit | 132 tests passed, zero skips, original Node signal and HTTP smoke PASS, Python 3.13.5; 11 new durable ticket, API and read-only quote integration tests. Actual live broker inputs/ownership and Python 3.11 VM verification pending. |
| 06–07 | Pending | Journal, claim/submit/reconcile, cutoff and alert, actual ownership/import, ledger retry. |
| 08–09 | Pending | Actual private UI/notification tests, timer/deadline/heartbeat, backup and restore, all 30 scenarios and scheduled zero-order DRY_RUN. |
| 10–11 | Not authorized | Explicit per-user CNC approval only after release evidence; MTF remains Phase 11. |

Phase 04 preserved blobs: `strategy.py` 02a94ddaf40e7c88b45fcfd6f90c6f8b8c95e719; `trinity_source.py` a2e08437692b6efe1ce9f007924c2dc5bd2928f6; `test_strategy.py` ee374cf7f8a39912090ac746b503e8d5ec18044c. Original JS blob 008c4372fd945a133d5eef6e7215ec9c190af2ac; original JS test blob 5b1738e78b99c8ee5d5e082d9bb24ae5c4582886. Parity compares actual JS against Python, not another reimplementation. Live installed source and actual UI/Telegram parity remain pending.

## 30-case register

Partial means relevant offline unit/subsystem tests passed, but the full acceptance scenario is not complete. Pending means not yet demonstrated. Do not count pytest parameterizations as completed acceptance cases.

| ID | Phase | State | Evidence / remaining acceptance |
|---|---|---|---|
| A01 | 03/08 | Partial | Dedicated credentials and route identity; stale environment ignored. Owner-facing source-conflict evidence pending. |
| A02 | 03/05 | Partial | Malformed funds and failed identity rejected, no stale funds. Pure sizing independently permits verified SELL with unknown BUY cash; real eligibility and runner pending. |
| A03 | 03/08 | Partial | Encrypted per-user renewal, serialization and simultaneous independent reads. TOTP failure/recovery/restart and one owner event pending. |
| A04 | 08/09 | Partial | Status and plan endpoints read local data; 15 repeated authenticated plan refreshes made zero broker calls in tests. Pending-order polling and live UI pending. |
| A07 | 05/06 | Partial | Dhan full quote adapter and sizing reject missing trade time, stale, wrong-session, wrong-ID and Yahoo quotes. Broker timezone/actual quote semantics and execution recheck pending. |
| A08 | 03/05/06 | Partial | Exact NSE EQ resolution, ambiguity and all four arithmetic tick fixtures passed. Ticket limit serialization checked; final broker request and current master pending. |
| B01 | 06/07 | Pending | ACK with zero fills; no ledger change. |
| B02 | 06 | Pending | Lost response after acceptance; restart and resolve existing attempt. |
| B03 | 06 | Pending | Definitive rejection never resubmitted by polling. |
| C01 | 07 | Pending | Preserve personal lots and repeat import across restart. |
| C02 | 07 | Pending | Sell only 28 strategy shares; preserve two personal shares. |
| C03 | 07 | Pending | Signed CNC movement; no double subtraction. |
| C05 | 03/07 | Partial | Valid empty holdings distinguished from malformed/failed responses; blocked/unsettled SELL checks pending. |
| C06 | 07 | Pending | Concurrent fill deduplication and local ledger failure recovery. |
| D01 | 08 | Pending | Scoped notification configuration during unresolved order. |
| D02 | 09 | Pending | Expected runtime process, generation, authenticated readiness. |
| D03 | 06/09 | Partial | Pause persists and invalidates prior ticket approvals/reservations; open-order tracking/cutoff after restart pending. |
| D04 | 08/09 | Pending | Runner heartbeat goes stale while UI remains available. |
| D05 | 08 | Pending | Private transport failure and notification-only retry. |
| D06 | 06/08 | Partial | Concurrent ticket preparation and duplicate approval, foreign-user denial tested; single broker submission claim and Telegram denial pending. |
| D07 | 09 | Pending | Actual service-user startup errors and occupied port. |
| D08 | 09 | Partial | Local dependency import and HTTP smoke passed on 3.13.5; exact 3.11 VM runtime pending. |
| D09 | 09 | Pending | Isolated encrypted restore, timer, ownership and pending order reconciliation. |
| T01 | 05/06 | Partial | Durable unique business intent, persisted version-specific approval, concurrent preparation, restart and stale-version rejection tested; pre/post-submit crash recovery pending Phase 06. |
| T02 | 04/07 | Partial | Actual-only source, read-only account separation, purchase-close parity and SELL cap to actual strategy quantity; verified import/idempotency pending. |
| T03 | 05/06 | Partial | Actual equity/cash/fees, durable atomic batch reservation, concurrent workers, versioned reapproval and pause tested offline; live cash/ownership and execution-time revalidation pending. |
| T04 | 06/07/08 | Pending | 15:25 independent alert, 60/40/10/30 case, full fill/cancel timeout/restart. |
| T05 | 04/06 | Partial | Latest verified ranking and next-session replacement; failed/partial/uncertain BUY journal pending. |
| T06 | 04/09 | Partial | Verified session checks, stale feed, calendar gaps and ticket window rejection; IST midnight, year change and post-cutoff restart pending. |
| T07 | 03/06/08 | Partial | Distinct route/identity/credential tests and peer survival; concurrent pending cancellation and private alert pending. |

## Release evidence (both accounts independently)

All live/staging evidence pending: observed static egress and broker registration, real funds identity, API/market-data permission, DDPI/eDIS, verified import or confirmed empty account, actual session/CSRF checks, 15:10 private ticket and 15:25 alert delivery, several scheduled zero-mutation rehearsals with restart evidence, separate explicit Phase 10 approval. Calendar source/hash, off-VM restore, actual VM runtime, and heartbeat are also pending. Do not infer broker-specific route, exchange acceptance, or trading permission from generic IP echo or local tests.
