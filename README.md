# Trinity Executor

Independent execution companion for an actual equity portfolio. Manual Approval is the default; Automatic and Paused are saved preferences. CNC delivery first; MTF is a later extension. No paper trading or model portfolio dependency.

**Phase 09 offline source milestone.** Isolated synthetic DRY RUN scheduler, encrypted SQLite backup/restore utility and integrated regression evidence. See [Phase 09](docs/PHASE_09.md) and the [final offline verification and staging procedure](docs/PHASE_09_COMPLETION.md). No live broker mutation adapter, production account writes, installed timer or deployment. Actual scheduled staging acceptance is outstanding.

## Local development (Python 3.11)

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
.venv/bin/python scripts/smoke.py
.venv/bin/python -m executor
```

In a separate terminal: `curl --fail http://127.0.0.1:8775/healthz`. Stop the server with Ctrl+C. The service template is not installed or enabled by these commands.

For full regression testing, run inside the dashboard checkout so the original Trinity JS, ledger and auth source are available. In a separate checkout set `TRINITY_PARITY_SOURCE` and `TRINITY_LEDGER_SOURCE` to the corresponding reviewed source files (auth beside ledger). Skipped integration tests do not satisfy the release criteria.

Private runtime directories are optional in this foundation. To initialize them explicitly, use an existing private parent directory and pass local account aliases:

```sh
.venv/bin/python -m executor.paths --root /path/to/executor --user account-one --user account-two
```

The actual deployment specification and account configuration are maintained privately. Never commit credentials, tokens, database files, runtime data, deployment secrets, or proprietary strategy source. See [development roadmap](docs/DEVELOPMENT_PLAN.md).

## Independent-repository regression and onboarding

The workflow detects SHA-1/SHA-256 from its event commit and verifies the exact fetched revision. Full regression uses three reference files pinned to the original dashboard checkpoint; if the dashboard is private, set the repository Actions secret `TRINITY_REFERENCE_TOKEN` to a read-only token scoped to that dashboard. Do not copy the reference source or credentials into this repository. Missing reference files or any skipped pytest case prevent release acceptance.

The WebUI service requires the reviewed active app and accounts paths in the service template. Starting holdings are read-only broker observations, re-fetched at confirmation; no ledger trades are synthesized. A nonempty strategy allocation must match existing actual Trinity ledger quantities. Record missing actual trade history in Trinity first, then fetch again. Ambiguous/non-NSE holdings, open position exposure or mismatched quantities fail closed. MTF is offline preview only; explicit trusted MTF scrip eligibility/margin, cash and fee evidence are required and full notional is reserved. No live MTF transport or authorization is provided. Both source release constants remain None.
