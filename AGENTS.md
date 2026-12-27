# CandlePilot — instructions for this branch

- Keep this implementation on `codex-agent`. Do not merge or overwrite Qwen's
  independent agent without the user's instruction.
- The user prohibits all Bitcoin activity. Never buy, sell, short, convert,
  transfer, pledge, or liquidate BTC, XBT, wrapped Bitcoin, Bitcoin derivatives,
  or Bitcoin-linked instruments. This applies to normal trading, rebalancing,
  risk exits, and emergency actions. Never add a model/config override.
- Every brokerage write must pass deterministic asset validation. New adapters
  must use the same policy. Do not replace the positive instrument allowlist
  with an unrestricted universe. Any change to the approved universe must still
  exclude Bitcoin exposure, including underlying and settlement currencies.
- Existing Bitcoin belongs to the user, not the agent. Do not include it in
  the $100 agent budget, collateral, available funds, profits, high-water mark,
  or the $40 trailing-loss calculation. Ownership of managed positions must
  be derived from reconciled agent fills, not whole-account holdings.
- Do not use an account-wide liquidation operation. A shutdown must affect
  only identified agent-owned, approved positions and orders.
- Live execution runs only through `live_agent.py --run` using the fixed $100
  capital / $40 trailing policy in live_book.py. The old $300 policy is replaced.
  Account-list access does not prove trading readiness or a profitable edge.
  Shutdown thresholds are not guaranteed execution prices or balance floors.
- Live entries are capped at $20 each, one owned position at a time, four entries
  per UTC day. Use the reconciled ownership ledger; never whole-account equity.
  Preserve the immutable Bitcoin guard. Options/futures/leverage stay disabled.
- No test may submit real orders. No real credentials are available here.
- Never read, print, commit, or send private API keys or token caches. Live
  credentials and token caches must remain separate from sandbox credentials.
- Run `python -m unittest discover -s tests -v` for relevant changes. Tests must
  not connect to a user's live account or place real orders.

- New live buys require current symbol-specific news and a primary report,
  validated with evidence.py. Never add a model/config bypass or fabricate
  evidence. Cached publication/retrieval dates and model citations must be
  rechecked at submission. Source failures must never block owned risk exits.
- SEC filing metadata is not report content. ETFs/spot crypto must not be
  given fabricated corporate earnings. Current news is never historical
  backtest input. Keep source fetching separate from broker credentials.

- Linked crypto can report zero standalone cash. Require positive crypto API
  buying power and cap it by real settled USD in the verified cash brokerage.
  Never use BTC, market value, NAV or margin to increase available funds. The
  shared pool must not be added twice to the fixed agent ledger. Missing fields
  remain a blocker; do not substitute the user's app display for API evidence.
