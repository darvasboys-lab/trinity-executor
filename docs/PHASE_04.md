# Phase 04 — actual portfolio strategy integration

Read-only strategy planning, based on the approved Trinity V2 baseline. No model positions, model cash, simulated fills, or backtest data are read. No broker order methods, public plan endpoint or scheduling are added here.

Resolve the installed active application once, read the matching verified previous-session dashboard status, sealed signal archive, panel and exchange calendar. Read the actual account's SQLite events in read-only mode and reuse the installed ledger's replay function (the same replay as UserLedger.snapshot, without its database initialization side effects). Installed source paths and account aliases are operator controlled.

Preserve published ranking order, maximum three actual holdings and one per sector. Existing holdings occupy their slots even when an exit is due or partially filled. After a completed sale, a replacement can be selected only from that sale day's verified EOD ranking or a later verified session. A missed buy is reconsidered on each new verified session. A confirmed sale on the execution day does not open a new slot using yesterday's ranking.

Use the verified purchase-day closing price, never actual fill cost, for permanent EMA30 activation at +7.5%. Strict close below the active EMA triggers SELL for the following session, and the first verified closing break remains due while shares remain held. A new purchase without verified entry history waits. Fully closed actual trades supply the net-loss count; five consecutive losses trigger 1/6 sizing for ten signal sessions, inclusive of the trigger; otherwise 1/3. A non-loss resets the loss streak. Today's fills do not change yesterday's signal.

Equity estimate is actual ledger cash plus actual shares valued at the verified signal-day close, expressed in paise, not live equity or the initial allocation setting. Phase 05 will calculate actual order quantities using current prices, cash, broker funds and fees; it must consider outstanding orders and ownership. Phase 04 does not place orders.

## Private operator check (after staging)

Run from the executor installation directory with the operator account that owns the existing portfolio files:

```sh
python -m executor.trinity_source --user udit
python -m executor.trinity_source --user aman
```

Optional arguments: --trade-date, --active-app, --accounts, --calendar. Output contains private account information: never paste it into public logs or GitHub. Use the current trading date, not a historical backtest. A reviewed exchange calendar for 2027 must be installed before planning that year.

## Verification

23 Phase 04 tests passed locally on Python 3.13.5 using isolated fictional fixtures, including read-only file byte comparison. Existing JavaScript signal and risk rules were reviewed at the approved baseline; a live VM replay and direct cross-language parity test are still pending. The earlier Phase 03 suite and full combined branch suite are not claimed as run. Production Python 3.11 and actual account/source integration remain unverified. No deployment or order execution.
