import json
from pathlib import Path
import sys
import unittest
from datetime import datetime, timezone
from unittest.mock import Mock, patch
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core import Bar, sample_bars
from analysis_tools import analyze_candles
from news_research import parse_feed, SourceRedirects, safe_url
from research_agent import ResearchMonitor, compact_comparison
from model import LocalModel


class ResearchTests(unittest.TestCase):
    def test_pattern_and_simple_indicators(self):
        bars=sample_bars(31)
        bars[-2]=Bar(bars[-2].time,101,102,98,99,100)
        bars[-1]=Bar(bars[-1].time,98,104,97,103,200)
        result=analyze_candles(bars)
        self.assertIn('bullish engulfing',result['patterns'])
        self.assertGreaterEqual(result['rsi14_simple'],0)
        self.assertLessEqual(result['rsi14_simple'],100)
        self.assertGreater(result['atr14_simple'],0)
        self.assertFalse(result['uniform_one_minute'])

    def test_analysis_does_not_depend_on_future(self):
        bars=sample_bars(100)
        before=analyze_candles(bars[:60])
        bars[60:]=sample_bars(40)
        self.assertEqual(before,analyze_candles(bars[:60]))
        with self.assertRaises(ValueError):analyze_candles(bars[:20])

    def test_flat_candles_are_defined(self):
        bars=[Bar(b.time,100,100,100,100,0) for b in sample_bars(30)]
        result=analyze_candles(bars)
        self.assertEqual(result['rsi14_simple'],50)
        self.assertEqual(result['atr14_simple'],0)
        self.assertIsNone(result['relative_volume20'])

    def test_feed_filters_unverifiable_stale_and_future_items(self):
        def item(date,url='https://www.federalreserve.gov/newsevents/a.htm'):
            return f'<item><title>Headline</title><link>{url}</link><pubDate>{date}</pubDate></item>'
        raw=('<rss><channel>'+item('Fri, 25 Dec 2026 08:00:00 GMT')+item('Fri, 25 Dec 2026 08:00:00 GMT')+
             item('Fri, 25 Dec 2026 11:00:00 GMT')+item('Fri, 01 Jan 2021 00:00:00 GMT')+
             item('invalid')+item('Fri, 25 Dec 2026 08:00:00 GMT','http://127.0.0.1/private')+'</channel></rss>').encode()
        rows=parse_feed(raw,datetime(2026,12,25,9,tzinfo=timezone.utc))
        self.assertEqual(len(rows),1)
        self.assertEqual(rows[0]['published_at'],'2026-12-25T08:00:00+00:00')
        with self.assertRaises(ValueError):parse_feed(b'<!DOCTYPE rss><rss/>')
        self.assertFalse(safe_url('https://www.federalreserve.gov.evil.test/feed'))
        with self.assertRaises(ValueError):SourceRedirects().redirect_request(None,None,302,'',{},'http://localhost/')

    def test_read_only_monitor_deduplicates_and_handles_model_failure(self):
        class DataOnly:
            accounts={'EQUITY':'ignored'}
            def bars(self,symbol):return sample_bars(80)
        reviewer=Mock()
        reviewer.research.side_effect=ValueError('invalid')
        monitor=ResearchMonitor(DataOnly(),reviewer)
        rows=monitor.cycle()
        self.assertEqual(len(rows),3)
        self.assertEqual({r['symbol'] for r in rows},{'SPY','QQQ','IWM'})
        self.assertTrue(all('model_status' in r for r in rows))
        self.assertEqual(monitor.cycle(),[])

    def test_watch_reads_evidence_snapshots_without_network(self):
        from evidence_fixtures import StaticEvidence
        class Source:
            accounts={'EQUITY':'ignored'}
            def bars(self,symbol):return sample_bars(80)
        monitor=ResearchMonitor(Source(),news=True,evidence=StaticEvidence())
        rows=monitor.cycle()
        self.assertTrue(all('Fresh news' in row['evidence_status'] for row in rows))
        self.assertEqual(monitor.cycle(),[])

    def test_review_receives_analysis_but_remains_veto_only(self):
        model=LocalModel()
        with patch.object(model,'chat',return_value={'allow':False,'reason':'uncertain'}) as chat:
            self.assertFalse(model.review(sample_bars(40),'trend')['allow'])
        payload=chat.call_args.args[1]
        self.assertIn('analysis',payload)
        self.assertEqual(len(payload['candles']),12)
        self.assertNotIn('news',payload)

    def test_comparison_drops_large_curves_and_labels_simulation(self):
        result=compact_comparison(sample_bars(100))
        self.assertIn('NOT the live',result['simulation_scope'])
        self.assertTrue(all('curve' not in parts['evaluation'] for parts in result['results'].values()))

if __name__=='__main__':unittest.main()
