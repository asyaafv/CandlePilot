"""Deterministic, long-only strategy and simulation engine. Standard library only."""
from __future__ import annotations

import csv
import io
import math
import random
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone

UTC = timezone.utc
STRATEGIES = {
    "trend": {"name": "Trend follower", "rule": "Long when SMA(10) > SMA(30); exit when it is not. Warm-up: 30 bars."},
    "breakout": {"name": "Channel breakout", "rule": "Enter above the preceding 20 highs; exit below the preceding 10 lows. Current bar excluded from channels."},
    "engulfing": {"name": "Bullish engulfing", "rule": "A bullish real body contains the preceding bearish real body, and close > SMA(20). Exit after 5 bars or close < SMA(20)."},
}


def timestamp(value):
    if isinstance(value, (int, float)) or str(value).replace('.', '', 1).isdigit():
        n = float(value)
        return datetime.fromtimestamp(n / 1000 if n > 1e11 else n, UTC)
    dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if dt.tzinfo is None:
        raise ValueError("Timestamps must include timezone, e.g. 2026-01-02T14:30:00Z")
    return dt.astimezone(UTC)


@dataclass(frozen=True)
class Bar:
    time: str
    open: float
    high: float
    low: float
    close: float
    volume: float

    def __post_init__(self):
        timestamp(self.time)
        values = (self.open, self.high, self.low, self.close, self.volume)
        if not all(math.isfinite(v) for v in values):
            raise ValueError("Non-finite candle value")
        if min(values[:4]) <= 0 or self.volume < 0:
            raise ValueError("Prices must be positive; volume nonnegative")
        if self.high < max(self.open, self.close) or self.low > min(self.open, self.close) or self.low > self.high:
            raise ValueError("Invalid candle high/low")


def validate_bars(bars):
    if len(bars) < 61:
        raise ValueError("Provide at least 61 chronological candles")
    times = [timestamp(b.time) for b in bars]
    if any(b <= a for a, b in zip(times, times[1:])):
        raise ValueError("Candles must have unique, strictly increasing timestamps")
    if len(bars) > 100000:
        raise ValueError("Maximum 100,000 candles")
    return bars


def read_csv(content):
    reader = csv.DictReader(io.StringIO(content.lstrip('\ufeff')))
    required = {'time', 'open', 'high', 'low', 'close', 'volume'}
    if not required.issubset(set(reader.fieldnames or [])):
        raise ValueError("CSV headers must include time,open,high,low,close,volume")
    return validate_bars([Bar(r['time'], *(float(r[k]) for k in ['open', 'high', 'low', 'close', 'volume'])) for r in reader])


def sample_bars(n=700):
    """Synthetic fixtures, never market evidence. Seeded for reproducibility."""
    rng, price, bars = random.Random(42), 100.0, []
    start = datetime(2025, 1, 1, tzinfo=UTC)
    for i in range(n):
        op = price * math.exp(rng.gauss(0, .003))
        drift = .002 if i < 220 else (-.0012 if i < 440 else .0003)
        price = op * math.exp(drift + rng.gauss(0, .012))
        bars.append(Bar((start + timedelta(days=i)).isoformat(), op,
                        max(op, price)*(1+rng.random()*.009),
                        min(op, price)*(1-rng.random()*.009), price, rng.randint(10000, 100000)))
    return bars


def signal(bars, strategy, held=False, held_bars=0):
    if strategy not in STRATEGIES:
        raise ValueError("Unknown strategy")
    if len(bars) < 30:
        return 'hold', 'Warming up: need 30 completed candles'
    closes = [b.close for b in bars[-30:]]
    last = bars[-1]
    if strategy == 'trend':
        target = sum(closes[-10:])/10 > sum(closes)/30
        return ('buy' if target and not held else 'sell' if held and not target else 'hold'), 'SMA(10) compared with SMA(30)'
    if strategy == 'breakout':
        if held and last.close < min(b.low for b in bars[-11:-1]):
            return 'sell', 'Close below prior 10-bar low'
        if not held and last.close > max(b.high for b in bars[-21:-1]):
            return 'buy', 'Close above prior 20-bar high'
        return 'hold', 'No channel trigger'
    avg = sum(closes[-20:])/20
    prev = bars[-2]
    if held and (held_bars >= 5 or last.close < avg):
        return 'sell', 'Five-bar holding period or close below SMA(20)'
    pattern = (prev.close < prev.open and last.close > last.open
               and last.open <= prev.close and last.close >= prev.open and last.close > avg)
    return ('buy' if pattern and not held else 'hold'), 'Bullish body engulfing with SMA(20) filter' if pattern else 'No engulfing trigger'


@dataclass
class Limits:
    initial_cash: float = 10000
    allocation: float = .10
    daily_loss: float = .02
    drawdown: float = .10
    stop_loss: float = .03
    cost_bps: float = 10  # one-way aggregate spread + fees + slippage assumption

    def __post_init__(self):
        if not all(math.isfinite(float(v)) for v in asdict(self).values()):
            raise ValueError('Limits must be finite')
        if not 100 <= self.initial_cash <= 10000000:
            raise ValueError('Simulated balance must be $100–$10,000,000')
        for name in ('allocation', 'daily_loss', 'drawdown', 'stop_loss'):
            if not 0 < getattr(self, name) <= (.25 if name == 'allocation' else .5):
                raise ValueError(f'Invalid {name}')
        if not 0 <= self.cost_bps <= 200:
            raise ValueError('Cost assumption must be 0–200 basis points per side')


class Simulation:
    def __init__(self, limits=None, state=None):
        self.limits = limits or Limits()
        self.s = state or dict(cash=self.limits.initial_cash, qty=0, entry=0, entry_cost=0,
                              held_bars=0, peak=self.limits.initial_cash,
                              day='', day_equity=self.limits.initial_cash,
                              halted=False, pending=None, trades=[], fills=[], curve=[])

    def equity(self, price):
        return self.s['cash'] + self.s['qty']*price

    def fill(self, side, price, time, reason):
        s, limits = self.s, self.limits
        rate = limits.cost_bps/10000
        execution = price*(1+rate if side == 'buy' else 1-rate)
        if side == 'buy':
            budget = min(s['cash'], self.equity(price)*limits.allocation)
            qty = math.floor(budget/execution)
            if qty < 1:
                return
            s.update(qty=qty, entry=execution, entry_cost=qty*execution, held_bars=0)
            s['cash'] -= qty*execution
        else:
            qty = s['qty']
            if qty <= 0:
                return
            proceeds = qty*execution
            pnl = proceeds - s['entry_cost']
            s['cash'] += proceeds
            s['trades'].append(dict(time=time, pnl=pnl, reason=reason))
            s.update(qty=0, entry=0, entry_cost=0, held_bars=0)
        s['fills'].append(dict(time=time, side=side, qty=qty, price=execution, reason=reason))

    def step(self, history, strategy, allow_entry=True):
        """Execute previous closed-bar signal at current open, then evaluate current close."""
        bar, s, limits = history[-1], self.s, self.limits
        day = timestamp(bar.time).date().isoformat()
        if s['day'] != day:
            # Carry previous marked equity so overnight gaps count in the new day's P/L.
            s['day'], s['day_equity'] = day, s['curve'][-1]['equity'] if s['curve'] else self.equity(bar.open)
        opening_equity = self.equity(bar.open)
        opening_loss = opening_equity <= s['day_equity']*(1-limits.daily_loss)
        if opening_equity <= s['peak']*(1-limits.drawdown):
            s['halted'] = True
        pending = s['pending']
        s['pending'] = None
        if pending and (pending['side'] == 'sell' or (allow_entry and not s['halted'] and not opening_loss)):
            self.fill(pending['side'], bar.open, bar.time, pending['reason'])
        if s['qty']:
            s['held_bars'] += 1
            stop = s['entry']*(1-limits.stop_loss)
            if bar.low <= stop:
                self.fill('sell', min(bar.open, stop), bar.time, 'Simulated stop; gap-aware, not guaranteed live')
        equity = self.equity(bar.close)
        s['peak'] = max(s['peak'], equity)
        day_block = equity <= s['day_equity']*(1-limits.daily_loss)
        if equity <= s['peak']*(1-limits.drawdown):
            s['halted'] = True
        action, reason = signal(history, strategy, bool(s['qty']), s['held_bars'])
        if s['qty'] and (s['halted'] or day_block):
            action, reason = 'sell', 'Risk threshold: exit at next available open'
        if action == 'buy' and (s['halted'] or day_block or not allow_entry):
            action, reason = 'hold', 'Entry blocked by risk limit or model veto'
        if action in ('buy', 'sell'):
            s['pending'] = dict(side=action, reason=reason)
        s['curve'].append(dict(time=bar.time, equity=equity))
        return dict(action=action, reason=reason, equity=equity)


def metrics(sim):
    s, initial = sim.s, sim.limits.initial_cash
    curve = [initial] + [v['equity'] for v in s['curve']]
    peak, dd = initial, 0
    for v in curve:
        peak = max(peak, v)
        dd = max(dd, 1-v/peak)
    pnls = [t['pnl'] for t in s['trades']]
    wins, losses = [x for x in pnls if x > 0], [x for x in pnls if x < 0]
    return dict(net_return=curve[-1]/initial-1, max_drawdown=dd, round_trips=len(pnls),
                win_rate=len(wins)/len(pnls) if pnls else None,
                average_win=sum(wins)/len(wins) if wins else 0,
                average_loss=sum(losses)/len(losses) if losses else 0,
                expectancy=sum(pnls)/len(pnls) if pnls else None,
                ending_equity=curve[-1], open_position=s['qty'],
                evidence='Insufficient evidence: fewer than 30 completed trades' if len(pnls)<30 else 'Exploratory result; repeated testing can overfit')


def backtest(bars, strategy, limits, start=30, end=None):
    sim = Simulation(limits)
    for i in range(max(30, start), end or len(bars)):
        sim.step(bars[max(0, i-100):i+1], strategy)
    # Open positions remain marked to market. No invented final fill.
    result = metrics(sim)
    result['curve'], result['trades'] = sim.s['curve'], sim.s['trades']
    first = bars[max(30, start)]
    final = bars[(end or len(bars))-1]
    rate = limits.cost_bps/10000
    qty = math.floor(limits.initial_cash/(first.open*(1+rate)))
    value = limits.initial_cash-qty*first.open*(1+rate)+qty*final.close*(1-rate)
    result['buy_hold_return'] = value/limits.initial_cash-1
    result['benchmark_note'] = '100% buy-and-hold, entry and hypothetical exit costs; strategy capped at configured allocation. Exposure differs.'
    return result


def compare(bars, limits):
    validate_bars(bars)
    split = max(31, int(len(bars)*.7))
    if len(bars)-split < 20:
        raise ValueError('Need a longer sample for chronological evaluation')
    return dict(split=bars[split].time, note='Fixed 70/30 chronological split; evaluation is no longer untouched after viewing. No automatic strategy selection.',
                results={key: dict(development=backtest(bars,key,limits,30,split),
                                   evaluation=backtest(bars,key,limits,split)) for key in STRATEGIES})
