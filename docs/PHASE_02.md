# Phase 02 — account storage and existing login

Status: in development; not a production release.

Implemented: separate account SQLite files, initial allocated capital stored as integer paise, Manual Approval default with Automatic and Paused preferences, per-account Fernet encryption keys, internal credential read/write and presence checks. Runtime directories must be provisioned explicitly. No account or credential files belong in source control. The initial capital setting is not a substitute for actual portfolio equity; the existing portfolio ledger will provide that in later phases.

The key and database are both private runtime files. A copy of the database alone does not reveal credentials; a compromise of the service account or both files can. Recovery must preserve the matching key securely. Missing keys for existing credentials are not recreated.

Remaining: inspect and verify the deployed Trinity session and CSRF interfaces, map authenticated identities to configured aliases without trusting request-supplied aliases, expose authenticated settings and write-only credential setup, test real session isolation and Python 3.11 compatibility. No new login or broker connection. The current HTTP application still exposes only its Phase 01 health route. No trading behavior or deployment change.

Run the test suite from the executor directory after installing requirements-dev.txt. Nested Actions configuration is not active until the standalone repository exists. Do not claim test completion based on the presence of test files.
