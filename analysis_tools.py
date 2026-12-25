"""Deterministic candle descriptions. Inputs must be completed, chronological bars."""
from core import timestamp


def analyze_candles(bars):
    if len(bars) < 30:
        raise ValueError('Need 30 completed candles for analysis')
    bars = bars[-60:]
    if any(timestamp(b.time) <= timestamp(a.time) for a, b in zip(bars, bars[1:])):
        raise ValueError('Analysis requires chronological unique candles')
    closes = [b.close for b in bars]
    last, prev = bars[-1], bars[-2]
    body = abs(last.close-last.open)
    span = last.high-last.low
    upper = last.high-max(last.open,last.close)
    lower = min(last.open,last.close)-last.low
    patterns = []
    if span and body <= .1*span:
        patterns.append('doji')
    if body > 0 and lower >= 2*body and upper <= body and body/span <= .35:
        patterns.append('hammer-shaped candle (context required)')
    if body > 0 and upper >= 2*body and lower <= body and body/span <= .35:
        patterns.append('shooting-star-shaped candle (context required)')
    if prev.close < prev.open and last.close > last.open and last.open <= prev.close and last.close >= prev.open:
        patterns.append('bullish engulfing')
    if prev.close > prev.open and last.close < last.open and last.open >= prev.close and last.close <= prev.open:
        patterns.append('bearish engulfing')
    if last.high < prev.high and last.low > prev.low:
        patterns.append('inside bar')
    changes = [b-a for a,b in zip(closes[-15:],closes[-14:])]
    gain = sum(max(0,c) for c in changes)/14
    loss = sum(max(0,-c) for c in changes)/14
    rsi = 100-100/(1+gain/loss) if loss else (100 if gain else 50)
    ranges = [max(b.high-b.low,abs(b.high-a.close),abs(b.low-a.close)) for a,b in zip(bars[-15:],bars[-14:])]
    avg_volume = sum(b.volume for b in bars[-21:-1])/20
    sma10, sma30 = sum(closes[-10:])/10, sum(closes[-30:])/30
    times = [timestamp(b.time) for b in bars]
    return dict(as_of=last.time,patterns=patterns,close=last.close,sma10=sma10,sma30=sma30,
                trend='up' if sma10>sma30 else 'down_or_flat',rsi14_simple=rsi,
                atr14_simple=sum(ranges)/14,relative_volume20=last.volume/avg_volume if avg_volume else None,
                prior20_high=max(b.high for b in bars[-21:-1]),prior20_low=min(b.low for b in bars[-21:-1]),
                uniform_one_minute=all((b-a).total_seconds()==60 for a,b in zip(times,times[1:])),
                note='Descriptive observations, not probabilities or evidence of profitability. RSI/ATR use simple averages.')
