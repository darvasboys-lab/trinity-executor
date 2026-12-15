# Phase 03 routing and tick correction

No new production module, middleware, broker mutation or service. The same `AccountRoute` in `executor/dhan.py` selects a new bounded transport per call; `trust_env=False`, TLS verification, no direct fallback and no retries of uncertain authentication requests. `reader_for_account`, token renewal and authenticated Test Dhan Connection use the configured account identity. Scheduled renewal uses two independent tasks in the existing job. No actual egress configuration is installed.

Operator-only private configuration: `users/<account>/route.local.json`, mode 0600, under the provisioned executor runtime directory. For Udit, `mode: direct` is allowed. Aman requires `mode: bind` with a real RFC1918 `local_address` and dedicated static NAT, or `mode: https_proxy` with an operator-controlled HTTPS CONNECT tunnel (TLS verified; no credential-bearing URL; no TLS interception). Required fields `client_id`, `expected_ip`, `mode`; optional route-specific `local_address` or `proxy`. Client ID must match the encrypted credentials. Both accounts must have distinct client IDs and expected public IPv4 addresses. Do not commit the files, public addresses, client IDs or credentials. The application does not create interfaces, NAT, a proxy, whitelist entries or broker permissions. An invalid or missing peer route does not substitute for this account's route.

Test Connection observes public egress via `https://api.ipify.org` using the same route, no Dhan credentials or query parameters, compares intended IP, checks account/funds identity, and distinguishes unknown broker registration. Broker error codes/messages are sanitized; no fabricated DH-905. This generic observation cannot prove broker-specific routing, registration or trading readiness. Future order calls must use the same account route. Actual route provision, whitelist, live funds identity and DDPI/eDIS are manual verification items. No trial order.

## Tick evidence

Compact master `SEM_TICK_SIZE` divides by 100 exactly once with Decimal. Preserve actual tick size, not decimal precision or an artificial INR 0.05 ceiling. The supplied handover reports a 2026-12-14 master SHA-256 `d0b2997520b8daf2b75385dca9bc3215eb0b67cef7d98962170f73b22a21c304`; these row extracts are offline fixtures, not a new download or live prices.

| Symbol | ID | Raw | INR tick |
|---|---:|---:|---:|
| ORIENTHOT | 2493 | 1.0000 | 0.01 |
| SAILIFE | 27839 | 10.0000 | 0.10 |
| SANSERA | 5751 | 10.0000 | 0.10 |
| Synthetic | 10 | 5 | 0.05 |

`tick_price` rounds a candidate outward to the actual grid; `validate_tick_price` requires a positive, finite exact multiple and returns a decimal string. Phase 05 must recompute sizing at final limit and Phase 06 must revalidate final serialized broker price. No exchange acceptance claimed.

## Test instructions

From dashboard checkout root: `node test_trinity_v2_signal.js`. Then `cd trinity-executor; python -m pytest -q; python scripts/smoke.py`. For an isolated checkout, point `TRINITY_PARITY_SOURCE` at the exact installed JS source; if missing, parity tests skip and the parity gate is not satisfied. Record skips, runtime versions, commit, and exit codes. Nested workflows are not automatically root CI. See CORRECTION_CHECKLIST.md.
