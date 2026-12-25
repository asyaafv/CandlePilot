"""Read-only minute-candle research. Never submits orders or changes live policy."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import time

from analysis_tools import analyze_candles
from core import Limits, compare, read_csv
from news_research import fetch_news

ROOT = Path(__file__).resolve().parent


def compact_comparison(bars):
    report = compare(bars,Limits())
    for parts in report['results'].values():
        for result in parts.values():
            result.pop('curve',None)
            result.pop('trades',None)
    report['simulation_scope'] = 'Generic whole-share $10,000 research simulation; NOT the live $100 fractional ledger or execution rules.'
    return report


class ResearchMonitor:
    def __init__(self, source, reviewer=None, news=False):
        self.source, self.reviewer, self.news = source, reviewer, news
        self.seen = {}
        self.news_checked = 0
        self.headlines = {'status':'not_requested','items':[]}

    def cycle(self):
        # The market-data source supplies only completed M1 candles.
        from live_broker import UNIVERSE
        results = []
        if self.news and (not self.news_checked or time.monotonic()-self.news_checked >= 900):
            self.headlines = fetch_news()
            self.news_checked = time.monotonic()
        for symbol,kind in UNIVERSE.items():
            if kind not in self.source.accounts:continue
            try:
                bars = self.source.bars(symbol)
                if self.seen.get(symbol) == bars[-1].time:continue
                analysis = analyze_candles(bars)
                self.seen[symbol] = bars[-1].time
                row = dict(symbol=symbol,candle_analysis=analysis,news=self.headlines,
                           mode='READ ONLY — no orders or live strategy changes')
                if self.reviewer:
                    try:
                        row['hypothesis'] = self.reviewer.research(row)
                    except Exception:
                        row['model_status'] = 'Unavailable/invalid response; deterministic analysis retained.'
                results.append(row)
            except Exception:
                results.append(dict(symbol=symbol,status='Completed fresh candles unavailable; no analysis or orders.'))
        return results


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--csv',help='Analyze a historical candle CSV and compare three fixed strategies')
    parser.add_argument('--watch',action='store_true',help='Poll Webull completed M1 bars; read-only')
    parser.add_argument('--model',action='store_true',help='Ask LM Studio for unvalidated research hypotheses')
    parser.add_argument('--news',action='store_true',help='Fetch recent Federal Reserve headlines (15-minute watch cache)')
    parser.add_argument('--prompt',action='store_true',help='Privately prompt for live data credentials')
    args = parser.parse_args(argv)
    if bool(args.csv) == bool(args.watch):parser.error('Choose either --csv or --watch')
    from live_agent import load_model_settings
    load_model_settings()
    from model import LocalModel
    reviewer = LocalModel() if args.model else None
    if args.csv:
        bars = read_csv(Path(args.csv).read_text(encoding='utf-8-sig'))
        report = dict(source='User CSV; provenance not verified',candle_analysis=analyze_candles(bars),
                      comparison=compact_comparison(bars))
        if args.news:report['current_news_not_historical_backtest_input'] = fetch_news()
        if reviewer:report['hypothesis'] = reviewer.research(report)
        print(json.dumps(report,indent=2))
        return 0
    from live_broker import WebullLive, create_live_clients
    trade,data = create_live_clients(args.prompt)
    monitor = ResearchMonitor(WebullLive(trade,data),reviewer,args.news)
    print('READ-ONLY research. No orders. Bitcoin excluded. Ctrl+C stops this research window only.',flush=True)
    try:
        while True:
            for row in monitor.cycle():print(json.dumps(row,ensure_ascii=False),flush=True)
            time.sleep(60)
    except KeyboardInterrupt:return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except Exception:
        print('Research unavailable. Check local SDK, credentials, data permissions and LM Studio. Raw errors omitted.')
        raise SystemExit(1)
