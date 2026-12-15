# Trinity Executor

Independent execution companion for an actual equity portfolio. Manual Approval is the default; Automatic and Paused are saved preferences. CNC delivery first; MTF is a later extension. No paper trading or model portfolio dependency.

**Phase 05 source milestone.** The service reuses the existing Trinity login, stores private per-account settings, reads Dhan account and verified actual-portfolio data, and prepares and persists CNC ticket previews and version-specific approvals. See [Phase 05](docs/PHASE_05.md). No broker order methods, trading scheduler or live deployment.

## Local development (Python 3.11)

```sh
python3.11 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.txt
.venv/bin/python -m pytest -q
.venv/bin/python scripts/smoke.py
.venv/bin/python -m executor
```

In a separate terminal: `curl --fail http://127.0.0.1:8775/healthz`. Stop the server with Ctrl+C. The service template is not installed or enabled by these commands.

Private runtime directories are optional in this foundation. To initialize them explicitly, use an existing private parent directory and pass local account aliases:

```sh
.venv/bin/python -m executor.paths --root /path/to/executor --user account-one --user account-two
```

The actual deployment specification and account configuration are maintained privately. Never commit credentials, tokens, database files, runtime data, deployment secrets, or proprietary strategy source. See [development roadmap](docs/DEVELOPMENT_PLAN.md).
