import json
import math
import os
from pathlib import Path
import secrets
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core import Bar, Limits, Simulation, backtest, compare, read_csv, sample_bars, signal, timestamp
from store import Store
from model import LocalModel
from app import Agent, Handler
from http.server import ThreadingHTTPServer
from webull_bridge import WebullPaper, balances, flatten_orders, parse_bars

UTC=timezone.utc


def candle(i,op=100,close=100,low=None,high=None):
    return Bar((datetime(2026,1,1,tzinfo=UTC)+timedelta(days=i)).isoformat(),
               op,max(op,close)+1 if high is None else high,
               min(op,close)-1 if low is None else low,close,1000)


class EngineTests(unittest.TestCase):
    def test_fill_uses_next_open_not_signal_close(self):
        sim=Simulation(Limits(cost_bps=0,stop_loss=.5))
        bars=[candle(i,100+i,100+i) for i in range(31)]
        result=sim.step(bars,'trend')
        self.assertEqual(result['action'],'buy')
        self.assertEqual(sim.s['qty'],0)
        sim.step(bars+[candle(31,150,150)],'trend')
        self.assertEqual(sim.s['entry'],150)
        self.assertEqual(sim.s['fills'][0]['time'],candle(31).time)

    def test_future_data_cannot_change_prior_results(self):
        a=sample_bars(200)
        b=a[:120]+[candle(i,500,500) for i in range(120,200)]
        # Evaluate same observed prefix; altered future data must not enter the engine.
        x=backtest(a,'trend',Limits(),end=120)
        y=backtest(b,'trend',Limits(),end=120)
        self.assertEqual(x,y)

    def test_breakout_excludes_current_high(self):
        bars=[candle(i,100,100,99,101) for i in range(30)]
        bars.append(candle(30,100,103,99,110))
        self.assertEqual(signal(bars,'breakout')[0],'buy')

    def test_engulfing_precise_rule(self):
        bars=[candle(i,100,100) for i in range(29)]
        bars += [candle(29,101,99),candle(30,98,102)]
        self.assertEqual(signal(bars,'engulfing')[0],'buy')
        self.assertEqual(signal(bars,'engulfing',True,5)[0],'sell')

    def test_costs_charge_both_sides(self):
        sim=Simulation(Limits(cost_bps=100))
        sim.fill('buy',100,'t','test')
        self.assertEqual(sim.s['qty'],9)
        sim.fill('sell',100,'t','test')
        self.assertAlmostEqual(sim.s['cash'],9982)
        self.assertAlmostEqual(sim.s['trades'][0]['pnl'],-18)

    def test_stop_fills_at_gap_price(self):
        sim=Simulation(Limits(cost_bps=0,stop_loss=.03))
        sim.fill('buy',100,'t','test')
        sim.step([candle(i) for i in range(30)]+[candle(30,80,85,79,86)],'trend')
        self.assertEqual(sim.s['qty'],0)
        self.assertEqual(sim.s['fills'][-1]['price'],80)

    def test_model_veto_drops_pending_purchase(self):
        sim=Simulation(Limits())
        sim.s['pending']={'side':'buy','reason':'test'}
        sim.step([candle(i,100+i,100+i) for i in range(31)],'trend',False)
        self.assertEqual(sim.s['qty'],0)
        self.assertIsNone(sim.s['pending'])

    def test_model_veto_does_not_block_sell(self):
        sim=Simulation(Limits(cost_bps=0))
        sim.fill('buy',100,'t','test')
        sim.s['pending']={'side':'sell','reason':'test'}
        sim.step([candle(i) for i in range(31)],'trend',False)
        self.assertEqual(sim.s['qty'],0)

    def test_drawdown_latches_across_recovery(self):
        sim=Simulation(Limits(drawdown=.01,stop_loss=.5,cost_bps=0))
        sim.fill('buy',100,'t','test')
        sim.step([candle(i) for i in range(30)]+[candle(30,80,80,79,81)],'trend')
        self.assertTrue(sim.s['halted'])
        sim.step([candle(i,150,150) for i in range(32)],'trend')
        self.assertTrue(sim.s['halted'])
        self.assertNotEqual((sim.s['pending'] or {}).get('side'),'buy')

    def test_nonfinite_limits_rejected(self):
        for value in [float('nan'),float('inf'),-100]:
            with self.assertRaises(ValueError):Limits(initial_cash=value)

    def test_candle_validation(self):
        with self.assertRaises(ValueError):candle(0,high=90)
        with self.assertRaises(ValueError):candle(0,close=math.nan)
        with self.assertRaises(ValueError):timestamp('2026-01-01T12:00:00')

    def test_csv_rejects_duplicate_timestamps(self):
        rows='time,open,high,low,close,volume\n'+''.join(f'2026-01-01T00:00:00Z,100,101,99,100,10\n' for _ in range(70))
        with self.assertRaisesRegex(ValueError,'unique'):read_csv(rows)

    def test_lab_is_chronological_and_does_not_choose_winner(self):
        bars=sample_bars(150)
        r=compare(bars,Limits())
        self.assertEqual(r['split'],bars[105].time)
        self.assertNotIn('winner',r)
        self.assertEqual(set(r['results']),{'trend','breakout','engulfing'})
        self.assertTrue(all(v['evaluation']['curve'][0]['time']==bars[105].time for v in r['results'].values()))


class PersistenceTests(unittest.TestCase):
    def test_intent_is_unique_and_survives_restart(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d)/'db.sqlite'
            first=Store(path)
            self.assertTrue(first.reserve('id',{'side':'buy'}))
            second=Store(path)
            self.assertFalse(second.reserve('id',{'side':'buy'}))
            self.assertEqual(second.uncertain(),['id'])
            second.finish('id','acknowledged')
            self.assertEqual(first.uncertain(),[])
            first.db.close();second.db.close()

    def test_agent_restarts_paused_and_retains_cursor(self):
        with tempfile.TemporaryDirectory() as d:
            agent=Agent(Path(d))
            agent.stop.clear();agent.replay_tick();cursor=agent.cursor
            other=Agent(Path(d))
            self.assertTrue(other.stop.is_set())
            self.assertEqual(other.cursor,cursor)
            agent.store.db.close();other.store.db.close()


class BrokerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.store=Store(Path(self.temp.name)/'db')
        self.stop=threading.Event()
        self.trade=MagicMock();self.data=MagicMock()
        self.config=dict(symbol='SPY',strategy='trend',model_review=False,limits=asdict(Limits()))
        with patch.dict(os.environ,{'WEBULL_ACCOUNT_ID':'paper-account'}):
            self.bridge=WebullPaper(self.store,self.config,self.stop,self.trade,self.data)

    def tearDown(self):
        self.store.db.close();self.temp.cleanup()

    @staticmethod
    def res(data,code=200):
        r=MagicMock();r.status_code=code;r.json.return_value=data;return r

    def test_broker_ack_is_not_treated_as_fill_and_deduplicates(self):
        def place(account,orders):
            return self.res({'client_order_id':orders[0]['client_order_id'],'order_id':'broker-id'})
        self.trade.order_v3.place_order.side_effect=place
        first=self.bridge.submit('buy',1,100,'bar-time','test')
        second=self.bridge.submit('buy',1,100,'bar-time','test')
        self.assertEqual(first['action'],'buy')
        self.assertEqual(second['action'],'hold')
        self.assertEqual(self.trade.order_v3.place_order.call_count,1)

    def test_unknown_submission_not_retried(self):
        self.trade.order_v3.place_order.side_effect=TimeoutError()
        with self.assertRaisesRegex(ValueError,'uncertain'):
            self.bridge.submit('buy',1,100,'bar-time','test')
        self.assertEqual(len(self.store.uncertain()),1)
        self.bridge.submit('buy',1,100,'bar-time','test')
        self.assertEqual(self.trade.order_v3.place_order.call_count,1)

    def test_pause_blocks_submission(self):
        self.stop.set()
        result=self.bridge.submit('buy',1,100,'t','test')
        self.assertEqual(result['action'],'paused')
        self.trade.order_v3.place_order.assert_not_called()

    def test_sells_cannot_be_negative_or_short(self):
        for side,qty in [('short',1),('sell',-1),('buy',1.5)]:
            with self.assertRaises(ValueError):self.bridge.submit(side,qty,100,'t','test')
        self.trade.order_v3.place_order.assert_not_called()

    def test_margin_account_is_rejected(self):
        self.trade.account_v2.get_account_list.return_value=self.res([{'account_id':'paper-account','account_type':'MARGIN','account_class':'INDIVIDUAL_MARGIN'}])
        with self.assertRaisesRegex(ValueError,'Cash'):self.bridge.verify_account()

    def test_settled_cash_caps_funds_not_leveraged_buying_power(self):
        r=balances(dict(total_asset_currency='USD',total_net_liquidation_value='10000',total_day_profit_loss='-5',
                        account_currency_assets=[dict(currency='USD',cash_balance='4000',settled_cash='1000',buying_power='20000')]))
        self.assertEqual(r,(10000,1000,-5))

    def test_missing_settled_cash_fails_closed(self):
        with self.assertRaises(KeyError):
            balances(dict(total_asset_currency='USD',total_net_liquidation_value='10000',total_day_profit_loss='0',account_currency_assets=[dict(currency='USD',cash_balance='10000',buying_power='10000')]))

    def test_incomplete_bar_is_discarded(self):
        now=datetime(2026,12,23,15,0,tzinfo=UTC)
        rows=[dict(time=(now-timedelta(minutes=70-i)).isoformat(),open='100',high='101',low='99',close='100',volume='10') for i in range(71)]
        parsed=parse_bars({'result':[{'symbol':'SPY','result':rows}]},'SPY',now)
        self.assertEqual(len(parsed),69)  # excludes current and just-closed bar until 3-second grace
        self.assertTrue(all(timestamp(b.time)+timedelta(seconds=63)<=now for b in parsed))

    def test_order_pagination_blocks_overlap(self):
        with self.assertRaisesRegex(ValueError,'Too many'):
            flatten_orders({'data':[],'pagination_key':'next'})

    def test_unresolved_intent_blocks_new_activity(self):
        self.store.reserve('unknown',{})
        self.trade.order_v3.get_order_detail.return_value=self.res({'orders':[]})
        with self.assertRaisesRegex(ValueError,'reconcile'):self.bridge.reconcile()
        self.trade.order_v3.place_order.assert_not_called()

    def setup_tick(self, minutes_old=0, position=None, day_pnl=0):
        fixed=datetime(2026,12,23,15,0,30,tzinfo=UTC)
        class Clock(datetime):
            @classmethod
            def now(cls,tz=None):
                return fixed.astimezone(tz or UTC)
        self.clock=patch('webull_bridge.datetime',Clock)
        self.clock.start();self.addCleanup(self.clock.stop)
        self.trade.account_v2.get_account_list.return_value=self.res([dict(account_id='paper-account',account_type='CASH',account_class='INDIVIDUAL_CASH')])
        self.trade.account_v2.get_account_balance.return_value=self.res(dict(total_asset_currency='USD',total_net_liquidation_value='10000',total_day_profit_loss=str(day_pnl),account_currency_assets=[dict(currency='USD',cash_balance='10000',settled_cash='10000',buying_power='10000')]))
        self.trade.account_v2.get_account_position.return_value=self.res([position] if position else [])
        self.trade.order_v3.list_order_open.return_value=self.res({'data':[]})
        start=fixed.replace(second=0)-timedelta(minutes=101+minutes_old)
        rows=[]
        for i in range(100):
            price=100+i/10
            rows.append(dict(time=(start+timedelta(minutes=i)).isoformat(),open=price,high=price+.1,low=price-.1,close=price,volume=10000))
        self.data.market_data.get_batch_history_bar.return_value=self.res({'result':[{'symbol':'SPY','result':rows}]})
        self.trade.order_v3.place_order.side_effect=lambda a,orders:self.res({'order_id':'broker','client_order_id':orders[0]['client_order_id']})

    def test_tick_automates_one_capped_sandbox_entry(self):
        self.setup_tick()
        result=self.bridge.tick()
        self.assertEqual(result['action'],'buy')
        order=self.trade.order_v3.place_order.call_args.args[1][0]
        self.assertLessEqual(float(order['quantity'])*float(order['limit_price']),1000)
        self.assertEqual(order['instrument_type'],'EQUITY')
        self.assertEqual(order['support_trading_session'],'CORE')
        self.bridge.tick()
        self.assertEqual(self.trade.order_v3.place_order.call_count,1)

    def test_stale_candles_never_submit(self):
        self.setup_tick(minutes_old=20)
        with self.assertRaisesRegex(ValueError,'stale'):self.bridge.tick()
        self.trade.order_v3.place_order.assert_not_called()

    def test_partial_working_order_blocks_overlap(self):
        self.setup_tick()
        self.trade.order_v3.list_order_open.return_value=self.res({'data':[{'orders':[{'client_order_id':'a','status':'PARTIAL_FILLED'}]}]})
        result=self.bridge.tick()
        self.assertEqual(result['action'],'hold')
        self.trade.order_v3.place_order.assert_not_called()

    def test_daily_loss_blocks_entry(self):
        self.setup_tick(day_pnl=-201)
        result=self.bridge.tick()
        self.assertEqual(result['action'],'hold')
        self.trade.order_v3.place_order.assert_not_called()

    def test_model_failure_blocks_entry(self):
        self.setup_tick()
        self.config['model_review']=True
        with patch.object(LocalModel,'review',side_effect=TimeoutError()):
            self.assertEqual(self.bridge.tick()['action'],'hold')
        self.trade.order_v3.place_order.assert_not_called()

    def test_model_failure_never_blocks_risk_exit(self):
        self.setup_tick(position=dict(symbol='SPY',quantity='3',instrument_type='EQUITY',cost_price='200'))
        self.config['model_review']=True
        with patch.object(LocalModel,'review',side_effect=TimeoutError()) as model:
            self.assertEqual(self.bridge.tick()['action'],'sell')
            model.assert_not_called()
        order=self.trade.order_v3.place_order.call_args.args[1][0]
        self.assertEqual(order['side'],'SELL')
        self.assertEqual(order['quantity'],'3')


class ModelTests(unittest.TestCase):
    def test_nonlocal_url_blocked(self):
        with patch.dict(os.environ,{'LM_STUDIO_URL':'https://example.com/v1'}):
            with self.assertRaises(ValueError):LocalModel()

    def test_invalid_review_cannot_allow_entry(self):
        with patch.object(LocalModel,'chat',return_value={'allow':'true','reason':'test'}):
            with self.assertRaisesRegex(ValueError,'Invalid'):LocalModel().review(sample_bars(40),'trend')

    def test_requests_do_not_accumulate_history(self):
        model=LocalModel();model.model='test'
        fake={'choices':[{'message':{'content':'{"allow":true,"reason":"test"}'}}]}
        with patch.object(model,'request',return_value=fake) as request:
            model.review(sample_bars(40),'trend');model.review(sample_bars(40),'trend')
            self.assertEqual(len(request.call_args.args[1]['messages']),2)
            self.assertEqual(request.call_args.args[1]['max_tokens'],450)


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp=tempfile.TemporaryDirectory()
        cls.server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        cls.server.agent=Agent(Path(cls.temp.name));cls.server.csrf=secrets.token_urlsafe(32)
        cls.base='http://127.0.0.1:'+str(cls.server.server_port)
        cls.thread=threading.Thread(target=cls.server.serve_forever,daemon=True);cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown();cls.server.server_close();cls.thread.join()
        cls.server.agent.store.db.close();cls.temp.cleanup()

    def test_page_and_state_load(self):
        with urllib.request.urlopen(self.base) as r:
            self.assertIn(self.server.csrf,r.read().decode())
        with urllib.request.urlopen(self.base+'/api/state') as r:
            s=json.load(r);self.assertFalse(s['running']);self.assertEqual(s['config']['mode'],'demo')

    def test_post_without_token_rejected(self):
        req=urllib.request.Request(self.base+'/api/start',data=b'{}',headers={'Content-Type':'application/json','Origin':self.base})
        with self.assertRaises(urllib.error.HTTPError) as e:urllib.request.urlopen(req)
        self.assertEqual(e.exception.code,403)

    def test_cross_origin_rejected_even_with_token(self):
        req=urllib.request.Request(self.base+'/api/start',data=b'{}',headers={'Content-Type':'application/json','Origin':'https://attacker.invalid','X-CSRF-Token':self.server.csrf})
        with self.assertRaises(urllib.error.HTTPError) as e:urllib.request.urlopen(req)
        self.assertEqual(e.exception.code,403)

    def test_valid_lab_request_executes(self):
        req=urllib.request.Request(self.base+'/api/lab',data=b'{}',headers={'Content-Type':'application/json','Origin':self.base,'X-CSRF-Token':self.server.csrf})
        with urllib.request.urlopen(req) as r:self.assertIn('Comparison complete',json.load(r)['message'])
        self.assertIsNotNone(self.server.agent.lab)


if __name__=='__main__':
    unittest.main()
