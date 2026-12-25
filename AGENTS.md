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
  the $1,000 agent budget, collateral, available funds, profits, high-water mark,
  or the $300 trailing-loss calculation. Ownership of managed positions must
  be derived from reconciled agent fills, not whole-account holdings.
- Do not use an account-wide liquidation operation. A shutdown must affect
  only identified agent-owned, approved positions and orders.
- Live execution is not implemented/authorized by the connection-check result.
  Successful account-list access does not prove order permissions or a trading
  edge. The $300 trailing limit is an implementation requirement, not an active
  feature or guaranteed balance floor.
- Never read, print, commit, or send private API keys or token caches. Live
  credentials and token caches must remain separate from sandbox credentials.
- Run `python -m unittest discover -s tests -v` for relevant changes. Tests must
  not connect to a user's live account or place real orders.
