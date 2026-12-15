# Trinity Executor

Independent execution companion for an actual equity portfolio. Manual Approval is the default; Automatic and Paused are saved preferences. CNC delivery first; MTF is a later extension. No paper trading or model portfolio dependency.

**Phase 04 development.** The service exposes a loopback health endpoint and authenticated private settings with encrypted credentials. See [Phase 02](docs/PHASE_02.md). Read-only Dhan connectivity is implemented; see [Phase 03](docs/PHASE_03.md). Read-only actual portfolio signal planning is implemented; see [Phase 04](docs/PHASE_04.md). It cannot submit trades or write to existing account ledgers.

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

Temporary development location: the isolated executor branch of the dashboard repository. Do not merge into dashboard production. The nested GitHub Actions workflow is a template for the future standalone repository, not an active workflow in this temporary location. Move only this directory and its own history to the new repository.
