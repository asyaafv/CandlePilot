# Live runner: $100 allocation / $40 trailing shutdown

This branch now has a **production execution path**. `START_LIVE.bat` can place
real orders in Webull. The browser's existing Start/Pause controls remain for
paper trading. This is tested source code, not evidence of a profitable strategy.
Authenticated live order previews and data must be verified on your own PC.

## Your current policy

- Your account has $200; this runner assigns **$100** to its own bookkeeping.
  It does not adopt the whole account or its other holdings.
- The **$40 trailing rule replaces the old $300 rule**. Starting equity is $100
  and the initial trigger is $60. At a $120 high-water mark, it becomes $80.
  The peak and halt survive restarts; there is no daily reset of this rule.
- Triggering the rule blocks new entries, requests cancellation of owned buys,
  and requests exits of only reconciled agent-owned positions. It never calls
  account-wide liquidation. A halt does not automatically clear after recovery.
- **Bitcoin is prohibited**: no buys, sells, conversions, transfers, collateral,
  or liquidation. Existing BTC is ignored before quantity/price parsing and is
  never included in cash, profit, high-water marks, or liquidation candidates.
- The first live universe is fractional SPY/QQQ/IWM and spot ETHUSD/SOLUSD only.
  A symbol with pre-existing user holdings is excluded, so lots are not mixed.
  Options, futures, shorting, borrowing, transfers, and all other assets are off.
- Up to **$20 notional per entry**, one owned position at a time, at most four
  entry attempts per UTC day. The model cannot increase these limits.

**These are submission controls and shutdown triggers, not guaranteed account
floors.** Gaps, fees, delayed data, failed requests and execution can cause
losses beyond a trigger. $40 is 40% of the assigned starting capital.

## Windows setup

1. Download the latest **codex-agent** branch, extract it, and keep this folder
   in one stable location. Do not run multiple copies or run Qwen's live agent
   against the same money/accounts at the same time.
2. Run `install-webull.bat`. Python 3.12 is recommended for SDK dependencies.
3. Start your loaded model's LM Studio server. The live runner requires a valid
   structured model review for **new entries**. Exits never depend on the model.
4. If using a custom LM Studio URL/model/token, set it through your environment
   or existing local `.env`; the runner loads LM Studio settings only, never
   sandbox trading keys into its live client. The default URL is
   `http://127.0.0.1:1234/v1`.
5. Use `CHECK_LIVE_READY.bat`. It prompts privately for missing production App Key
   and App Secret, checks cash and market data, and requests **order previews**.
   It does not place/cancel orders. Approve any SDK device/2FA request in Webull.
6. Read the report. At least one eligible instrument and the model plus news/report evidence must pass.
   Stock checks need regular market hours, non-display API market data access,
   and Webull's fractional trading agreement. Crypto needs a funded account and
   current ETHUSD/SOLUSD data. A previous account-list success is not enough.
7. **Only when you intend real automatic orders**, run `START_LIVE.bat`.
   Keep that console and your PC awake with internet access. It prints the
   agent's equity, peak, trailing trigger, and current decision/recovery status.

Optional: copy `.env.live.example` to `.env.live` and enter live keys locally to
avoid retyping them. The file is ignored by Git. Never send keys or token caches
to ChatGPT, Qwen prompts, or GitHub. The SDK token cache is in ignored `conf/live/`.

Linked Webull accounts can have zero standalone crypto cash and still share
brokerage cash. The runner now accepts positive buying power reported for the
crypto account, capped by the verified cash brokerage's USD cash, settled cash
and buying power. A zero or missing crypto buying-power field still blocks
entries; the app's displayed amount is not substituted for the API response.
Separate positive crypto cash is capped by that account's buying power.
No transfer is made, no position/BTC value is used, and the shared pool is
never added twice to the agent's fixed $100 ledger. See the readiness report's
funding section for the source amounts and calculation method.

## Stop and recovery

Run **STOP_LIVE.bat** while leaving the live console open. This creates a stop
request that survives restart. The runner cancels only its own approved pending
buys, waits for confirmed cancellations/fills, then exits only its owned quantity.
For ETFs it must wait for regular hours. Crypto limit exits may remain unfilled.
Orders older than 90 seconds are canceled and reconciled before any replacement.

Closing the console or PC ends monitoring; it does **not** cancel working orders
or sell positions. If monitoring stops, inspect Webull and manage only the
agent's trades yourself. Bitcoin remains untouched by the runner.

The $40 portfolio trail and 3% position stop are **local checks**. Fractional ETFs
use market orders; the API documents fractional orders as market-only. This
version does not promise broker-hosted protective orders. Crypto exits use limit
orders. Neither guarantees a fill or a maximum loss. Markets can be closed or
halted; fresh quote checks and CORE restrictions block ETF orders in those cases.

State is in `data/live.sqlite3`, separate from the replay database. It includes
the account binding, original approved holdings, owned cumulative fills, fees,
cash, orders and peak. **Never delete/reset it to recover from an uncertain
order or a halt.** Do not copy live state into a second running installation.
The lock prevents a second runner in the same folder, not an unrelated bot.

If a submission times out, its intent stays reserved. The runner queries that
same client order ID; it does not resend it. Missing/ambiguous outcomes block new
orders. Manual changes to approved positions, another bot, or delayed broker
updates can cause inventory mismatch; new submissions wait for reconciliation.
Do not force a mismatch away by labeling the user's holdings agent-owned.

## Strategy and accounting

The initial signal is fixed SMA(10) > SMA(30) on completed one-minute candles.
Eligible signals are ordered by relative SMA separation. This is a research
hypothesis, not an estimate of which asset will be most profitable. The model
may veto an entry; it has no order tools. No signal means no trade.

Positions exit on trend reversal, a local 3% price-loss threshold, the portfolio
trailing trigger, a stop request, or the ETF end-of-session window. Quotes must
be recent and spreads no wider than 0.5%. Entry previews with estimated fees
above $0.50 are blocked. ETF entries use capped cash amounts; crypto entries use
rounded-down quantities at a limit price. Both are reserved before network
submission. There is no pyramiding or account-wide rebalancing.

The ledger starts with only the assigned $100. It derives inventory from its
own persisted broker order IDs and actual cumulative fills, not portfolio
balances. It charges actual reported fees or a conservative per-order fee
provision, whichever is larger. Unused provisions are retained, so displayed
equity may understate actual net performance. Unfinalized fees are not treated
as profits. Terminal owned orders are periodically rechecked for later fee
finalization without duplicating their fills. A fee/execution overrun can still exceed a reservation; it is flagged
and entries halt. The app cannot guarantee an exact $100 total-loss ceiling.

Software tests are offline and use mock brokerage responses. No real orders
were submitted in this workspace. Your readiness check does not itself establish
profitable performance, nor can it guarantee later API availability/execution.

## Commands

```text
python live_agent.py --prompt          # data/cash/model/order-preview checks
python live_agent.py --run --prompt    # REAL automatic trading
python live_agent.py --stop            # request owned-position exits
python -m unittest discover -s tests -v
```

The browser dashboard can show a read-only live summary from this same folder.
Its paper Start/Pause buttons do not start/stop the separate live process.

## Required source evidence for new buys

This update changes live entry readiness. Run **CHECK_EVIDENCE.bat** before
**CHECK_LIVE_READY.bat**. The first checks public sources only; neither places
orders. Do not start a second live copy or reset `data/live.sqlite3` to update.

Each new buy must have fresh, relevant ticker news plus a fetched primary report:

| Assets | News | Primary report context |
| --- | --- | --- |
| SPY / QQQ / IWM | Ticker-scoped Yahoo Finance RSS headline/summary | Federal Reserve macro report excerpt, published within 60 days |
| ETHUSD | ETH-USD headline/summary | Ethereum Foundation update excerpt, published within 90 days |
| SOLUSD | SOL-USD headline/summary | Current Solana operational-status snapshot, with last change date preserved |

News must be published within 72 hours. Every required source must have been
retrieved within 20 minutes, with no future timestamps. Background refreshes
run about every five minutes; publication dates are never renewed by fetching
again. Yahoo RSS is a public, unofficial feed and may lag, change or refuse
requests. Missing/stale data means no new buy, not "no bad news". Coverage is
limited; reports are context, not price forecasts. SEC filing links are optional
issuer/fund metadata and never satisfy the read-report requirement. To request
SEC metadata, set `SEC_USER_AGENT=Your Name your-real-email@your-domain.com` in
local `.env`. The contact identity is sent only to SEC in request headers, not
in model prompts, news requests or audit logs. No SEC key is needed.

The model receives compact excerpts, source IDs and timestamps alongside Webull
candles and a current quote. It must cite actual supplied news and report IDs.
Before submission code rechecks freshness and the cached source snapshot; any
missing, invented, changed or stale evidence blocks the buy. This checks source
provenance and coverage, not whether the reasoning is correct or profitable.
The strategy remains fixed SMA10/30; sources can inform the model's veto but
cannot expand the universe, change the budget or install a new strategy.

Evidence fetching runs in a separate background thread and does not share broker
credentials. Existing-position monitoring, cancellation and risk exits do not
wait for news, reports or model availability. Sources never authorize Bitcoin.
Each reviewed entry retains its excerpts, URLs, dates, source hashes, model
citations and market-data timestamps in the live audit journal. Submitted buys
also bind that snapshot to their client order ID. The read-only live dashboard
shows the latest reviewed evidence; research can continue separately.

All source parsing, failure handling and trading tests are offline fixtures.
Run the checks on your PC to establish actual feed, Webull and model availability.
No real orders were submitted during development.

## Reading source and readiness failures

CHECK_LIVE_READY.bat now prints its current stage: Webull connection, cash,
source evidence, quote, completed candles, order preview and local model.
Failures identify that stage, known missing response fields or controlled
Webull HTTP errors; raw SDK bodies and credentials stay hidden. Closed ETF
sessions are reported before requesting their cash balances. A successful
source check never substitutes for a successful account/data/preview check.

Report extraction prefers the actual article body, handles legacy Fed div
layouts and rejects navigation-only excerpts even in a previously cached
bundle. Explicit price-prediction/forecast headlines cannot satisfy required
news. Unrelated Ethereum AI-benchmark announcements do not satisfy its
operational/project-report selection. These are narrow heuristic filters,
not a guarantee that every remaining source is correct or price-relevant.
QQQ/IWM/ETH can legitimately have no qualifying headline; the output now
states that reason instead of returning an unexplained empty errors array.

## Linked crypto buying power

Reference: https://www.webull.com/help/faq/11111-Linking-Buying-Power . Webull
states that linked accounts share one cash pool while crypto cash can be zero.
The read-only readiness check reports only the relevant USD balance fields,
without account IDs, holdings, API keys or raw response bodies. Positive crypto
buying power is required. For linked funds, actual settled brokerage USD is an
additional conservative cap, so temporary credit or Bitcoin collateral cannot
expand usable funds. Unknown schemas fail closed. The $100 agent allocation,
$40 trailing shutdown, per-entry caps and Bitcoin prohibition remain enforced.
