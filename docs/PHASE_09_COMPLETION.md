# Phase 09 — final offline development and staging evidence runner

Baseline `79a5849d5a62c6577689f85d516e603289b5d4a0`. This source milestone completes the repeatable offline verification procedure and remaining rehearsal CLI integration. It does not certify production readiness. Phase 10 remains locked. No live order adapter, production deployment, actual account import, real Telegram delivery, or real scheduled session was performed. The 12 runtime modules and Phase 04 source remain unchanged in number and strategy content; no middleware or new daemon.

## Executed evidence

`python scripts/verify_phase09.py offline --fixture-references --reference-root <reviewed JS fixture directory> --ledger-source <reviewed ledger excerpt>` passed on Python 3.13.5. **277 passed, zero failures/skips** (10 additional tests beyond 267). All 30 handover cases have a passing map of relevant offline test families; all 19 R01–R07/G01–G12 regression families passed. The original signal test, five direct parity cases in pytest, JS UI fixture, isolated HTTP smoke, systemd timer-expression validation and compilation passed. Reference hashes checked against the existing reviewed JS and baseline ledger/auth excerpts. The full JUnit test run, not a manually entered test count, drives the case-level report. Missing families, skipped/failing collected parametrizations and failed subprocesses prevent the offline-pass result. This is not 30/30 integrated release acceptance: **0/30 final accepted**. Actual Python 3.11.18 is not available locally.

## Repeatable disposable checkout verification

Use a clean pinned checkout of the dashboard development branch, with the original dashboard JS, ledger and auth files present, and a private Python 3.11.18 virtualenv with `requirements-dev.txt` installed. From its `trinity-executor` directory:

```sh
PY=/absolute/path/to/verification-venv/bin/python
"$PY" scripts/verify_phase09.py offline --expected-commit "$(git rev-parse HEAD)"
```

Compare HEAD to the approved release checkpoint independently; the script verifies the supplied full SHA and refuses a dirty checkout. Full reference source hashes are checked; the fixture-excerpt option is local development only. The runner starts subprocesses with an isolated temporary HOME and a minimal environment, not real account credentials, and reports exit codes, interpreter, source fingerprints, counts and case evidence. `release_accepted` is always false. Use the tested interpreter version, not a passing smoke result alone.

## Read-only installed-source preflight (operator on authorized VM)

Use the reviewed regular-session JSON file(s) named YYYY.json in one absolute installed calendar directory. Pin each file to its reviewed SHA-256. Select the intended next regular trading date for which the immediately preceding close has been fully verified. Run:

```sh
"$PY" scripts/verify_phase09.py preflight \
  --active-app "$HOME/Trinity/v2/current/app" \
  --accounts "$HOME/Trinity/v2/accounts" \
  --auth-dir "$HOME/Trinity/v2/auth" \
  --trade-date YYYY-MM-DD \
  --calendar "$HOME/Trinity/v2/calendar/YYYY.json" \
  --calendar-sha256 REVIEWED_SHA256
```

Repeat paired calendar arguments for cross-year dates. The preflight checks the resolved active slot, archive and matching verified panel/status, private actual ledgers and `users.sqlite3` schema (`id`, `pw`, `chat`), both account plans via the existing loader against the explicit reviewed calendar, and exact interpreter version. No auth rows, holdings, cash, secrets or chat IDs are printed; no account data is created or changed. Reports are local operator evidence, not proof of broker readiness. A missing or changing source, wrong calendar hash, invalid schema or Python version gives a failed check. Actual source paths and actual broker permissions were not observed in this environment.

## Rehearsal procedure

Keep a fresh dedicated `rehearsal/executor` runtime outside the real executor and checkout. Initial synthetic mode may be set with `--init --fixture-automatic`; Manual Approval previews remain non-actionable and Paused remains respected. `scripts/rehearse.py --recorded <capture.local.json> --recorded-sha256 <reviewed hash>` consumes the private reviewed normalized capture described in earlier Phase 09 documentation. Optional `--replay-at 2026-12-15T15:10:00+05:30` pins the historical clock to an actual recorded sample (use the capture's actual date, not this example). Run chronologically on a fresh rehearsal root through preview, execution, cutoff and closing ticks. Historical replay requires a capture and cannot send private messages. The fake broker receipts and fill outcomes remain synthetic even when the strategy/quote/cash inputs are recorded; no actual UserLedger writes. Default timer retains `PrivateNetwork=true` and fake notification transport. The offline tests cover three synthetic-clock sessions and a recorded-format fixture replay, not real sanitized captures or actual scheduled VM sessions.

For separately authorized private delivery testing, initialize a **different empty rehearsal root** with `--init --fixture-automatic --send-private`, then use `--send-private --auth-dir <existing private auth directory>` at real scheduled ticks with the existing bot token provided by private operator environment. The flag selects the existing outgoing-only Telegram sender and existing owner pairing; never takes a browser destination. It is incompatible with historical replay. The journal binds fake/private mode permanently, so fake SENT records cannot count as actual receipts. The report labels PRIVATE_REQUESTED and includes per-account cumulative delivery state counts; SENT means the configured sender returned successfully, not independent recipient confirmation. Verify actual delivery with each owner. The default network-isolated timer cannot send Telegram; a reviewed separate staging configuration must explicitly allow the outgoing Telegram connection, with no Dhan transport, no production credentials or actionable approval links. No such timer was installed or messages sent here. All messages are DRY RUN.

## Outstanding release evidence

Actual broker profile/route observation and static whitelist for each user, DDPI/eDIS, current tick and symbol session acceptance, normalized cash/delivery and actual import, real authenticated browser/CSRF tests, official 2027 calendar, current closing-auction rules, real sanitized recorded input capture and review, several real scheduled zero-Dhan sessions including no signal, private delivery confirmation, off-VM encrypted backup and isolated recovery, installed service/timer and Python 3.11.18. The pre-live production execute/cutoff commands intentionally remain locked. A real production input collector and live mutation adapter are not authorized; do not infer their verified contracts from mocks. Do not ask for Phase 10 approval before all 30 integrated cases and all independent account evidence are accepted. No changes to any existing Sector-RS-Dashboard source or production runtime.
