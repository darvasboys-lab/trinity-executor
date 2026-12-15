# Phase 11 candidate — verification hold

Base: 353b8845bbe3c35596481c0b0a30fe1917ca3fba.

- CNC is the default; each user may opt into MTF. Product changes invalidate previous ticket settings.
- MTF sizing deliberately uses full notional within verified unpledged cash, not borrowed buying power. Require fresh reviewed account/scrip eligibility, margin, collateral exclusion, pledge and financing-charge evidence. Unknown evidence blocks MTF buys.
- Product-specific order identity, quantity evidence and fixture authorization remain separate. LIVE_CNC_RELEASE and LIVE_MTF_RELEASE are both None. No live release or actual broker order was attempted.
- MTF confirmed fills remain in the executor journal and are excluded from the CNC ledger. The current actual ledger cannot represent financed liabilities or interest. Financing-aware accounting, actual MTF holding plans and automatic exits remain release blockers; this is not a complete financed-position lifecycle.
- Notification paths use the release gate for DRY RUN labeling. Tickets, orders and pending MTF fills display their product.
- Focused account-store and MTF preview tests: 28 passed, 0 failed. Existing Node UI fixture passed. Added integration checks for mock authorization, reconciliation isolation and notification labels have not been executed.
- Full pytest, full compileall and Phase 09 verification are pending: the exact repository checkout was unavailable in the local sandbox. Do not advance the feature branch until all required checks pass. No production or VM changes.
