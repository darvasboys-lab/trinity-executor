# Consolidated locked-release correction

Based on 5c277a5. No changes to the Trinity V2.0 repository or its runtime. Both live-release constants remain unset. The cleanup path requires a future reviewed live-capable release and route-bound durable order claims; rehearsal remains mock-only. Existing legacy claims without route binding require operator review. Execution checks the account route once before the authorized job, not for every quote. Identity/route changes invalidate ticket generations and are refused while open orders exist; ordinary token renewal preserves approval. Unconfigured accounts with no open orders are reported separately.

The four trading service templates now use 180 seconds (prepare/cutoff/reconcile) and 240 seconds (execute), and execute receives the reviewed master hash. These are templates, not installed VM units. The five-minute trading window is still enforced. An interrupted job can require manual reconciliation; no new background daemon is introduced.

Royal Gold visual reference: Sector-RS-Dashboard revision 7290d0b, trinity_v2_gold.css, trinity_navigation.css and trinity_navigation.js. The independent Executor uses the matching palette and same-origin navigation destinations. No direct VM filesystem access was used. Actual browser and deployment acceptance remain required.

Unchanged: 180-second Trinity reference acceptance, +2% BUY limit, SELL market, private Telegram pairing, hard locks. Broker registration, historical broker schema, release integrity, installed timers/calendar and independent off-VM recovery remain separate acceptance requirements.
