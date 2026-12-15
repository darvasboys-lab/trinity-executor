# Phase 03 — read-only Dhan connection

Source implementation. No order methods or trading routes. User-facing connection test uses the existing authenticated session and CSRF. It returns only connectivity, check timestamp, broker trading balance, holding count and reported expiry; does not expose tokens. The settings-only status returns null for broker_connected (not checked) rather than claiming a connection or disconnection. Available trading balance may include collateral and is not Trinity equity or necessarily CNC cash.

Internal DhanReader methods: funds, holdings, positions, NSE_EQ last-price snapshot. All account data reads verify configured Dhan identity through funds first. Holdings are broker-wide and do not establish Trinity ownership. LTP received_at is local receipt time, not exchange trade time; Phase 05/06 must verify executable quote freshness independently. Market data permissions may be separately required.

Token refresh: PIN/TOTP generation when configured, otherwise Dhan RenewToken for an existing eligible access token. No blind retries. Existing API key/secret fields do not implement OAuth consent; that flow is outside this phase. Store token encrypted and validate funds identity. A failed post-refresh read is reported, not treated as connection success. Dhan credentials and TOTP secrets must be entered privately in the eventual setup UI, never GitHub or chat.

Instrument master: public compact CSV, exact NSE equity EQ symbols, exchange-specific IDs and tick sizes converted from paise to rupees (5 = INR 0.05). Invalid/incomplete download does not replace prior master. No guessed ID or fuzzy match.

Maintenance commands (not installed or scheduled yet):
python -m executor.jobs refresh-tokens
python -m executor.jobs refresh-master

Phase 09 will install the approved 17:00 IST schedule. No new daemon, no order execution, no model portfolio.

References: DhanHQ official SDK auth.py, DhanHQ market quote documentation, official instrument master reference. Live authentication, market data permissions, IP registration, delivery authorization, actual CSV validation and Python 3.11 VM testing remain pending. Mock tests are included; test execution must be recorded separately.
