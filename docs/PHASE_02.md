# Phase 02 — existing login and private settings

Implemented: existing same-origin Trinity session validation at the fixed loopback session endpoint; separate per-user databases; per-account encrypted credentials; write-only setup; Manual Approval default, Automatic, Paused, and resume to the previous mode; CNC only. Initial allocated capital is stored in paise; actual equity comes from the existing ledger in subsequent phases. No trading routes, broker calls, paper portfolio, or production changes.

## Local setup and interface

Provision the two approved local accounts using the existing paths initializer. Set TRINITY_PUBLIC_ORIGIN to the existing HTTPS origin (without a path), and optionally TRINITY_EXECUTOR_ROOT to the private runtime root. Do not expose the service publicly. The service binds to 127.0.0.1:8775. Nginx integration is a later deployment step.

- GET /api/trinity-executor/status — same-origin session cookie, returns personal mode, initial capital, CNC, credential presence, and broker connection status (false in Phase 02).
- POST /api/trinity-executor/setup — same-origin session cookie, Origin, X-Trinity-Action: executor-v1 and existing X-Trinity-CSRF; optional mode, capital_paise and complete credentials object. Fields: client_id and access_token or PIN and TOTP secret; optional api_key and api_secret. Credential format is preliminary until Phase 03 validates supported broker authentication. Never returns secrets.
- POST /api/trinity-executor/pause — same headers; boolean paused. Resuming restores previous non-paused mode.

The key and DB are private runtime files. Backups must preserve the matching key securely. No secrets, private configuration, or runtime files belong in Git. The HTTP layer rejects user selection from the request body.

Testing: local Python 3.13 service smoke and mocked session tests; full Python 3.11 production and real session verification remain pending. No live account or production service used in tests.
