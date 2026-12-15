# Development roadmap

| Phase | Scope |
|---|---|
| 00 | Architecture and interface specification (private, approved) |
| 01 | Standalone foundation, local health check, tests and service template |
| 02 | Reuse existing authentication, isolate accounts, encrypted settings |
| 03 | Read-only broker connection, instrument lookup and token renewal |
| 04 | Verified actual-portfolio signal integration and parity tests |
| 05 | Ticket preparation, sizing and approval |
| 06 | Order placement, duplicate prevention, partial fills and cancellation |
| 07 | Actual portfolio ledger and ownership, verified holdings import |
| 08 | Existing dashboard panel and private notifications |
| 09 | Scheduling, backups and end-to-end testing |
| 10 | Explicitly approved live CNC release |
| 11 | MTF and financing accounting |

No live order submission before Phase 10. Test fixtures are development-only. Preserve the existing strategy and do not depend on another bot at runtime. No production simulation mode. Failed buys are reconsidered using current verified signals. Incomplete sell orders require immediate notification at the end of the execution window, with cancellation status distinguished from confirmed cancellation. The account-specific master specification is maintained privately.

## Approved operational decisions

- Size new entries using current actual strategy equity, subject to available strategy and broker funds.
- CNC first; MTF deferred to Phase 11.
- Cancel unfilled remainders at 15:25 IST. Immediately alert privately for incomplete SELL orders, including pending/unknown cancellation. Do not advise overlapping manual orders until cancellation is confirmed.
- Use verified purchase-day close for the existing EMA30 activation rule. Actual fill prices are for accounting.
- Support one-time verified import separately for each account; exclude unrelated holdings.
- Re-evaluate unresolved BUYs using latest verified EOD rankings.
- Manual Approval default; Automatic and Paused are the other user-facing choices.
- No production simulation or model portfolio dependency.

## Phase 00 constraints and offline regression scope

Keep the original 12 modules and four essential checks. Phase 09 verification uses
DRY_RUN with zero broker orders, including modifications and cancellations.
Phase 10 starts in APPROVE (Manual Approval) after explicit release approval.
Never promote a verification ticket to a live order.

Use AuditBot_to_Trinity_Execution_Handover.md as offline pytest scenarios only.
Use mock transport and a fake clock where relevant. For persistent cases reopen
the same temporary SQLite journal. No second journal, OCO lot stitching, rollover
engine or read governor. No production dependency on the handover.

- Phase 03 and later integration: A01–A04, A07–A08, C05, T07.
- Phases 04–07: T01–T06, B01–B03, C01–C03, C06.
- Phases 08–09: D01–D09 and complete the cross-phase scenarios.

Use aggregate CNC quantities for C01–C03. Verify that selling 28 of 30 leaves
two unrelated shares intact across restart. Check request counts for A04.
These are coverage targets, not claims of passing end-to-end tests.
