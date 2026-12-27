import sys
from pathlib import Path
import tempfile
import os
import unittest
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from unittest.mock import MagicMock, patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from core import Bar
from live_book import LiveBook, LiveError, dec, validate_live_order
from live_agent import LiveEngine, entry_order, exit_order, SingleRunner, load_model_settings
from live_broker import WebullLive, parse_quote
from safety import AssetPolicyError
from store import Store

UTC=timezone.utc


def proposed(symbol='SPY',side='BUY',order_id='cl-test',amount='20'):
    d=dict(symbol=symbol,instrument_type='EQUITY',market='US',side=side,combo_type='NORMAL',client_order_id=order_id,
           order_type='MARKET',time_in_force='DAY',support_trading_session='CORE',entrust_type='AMOUNT',total_cash_amount=amount)
    if side=='SELL':
        d.pop('total_cash_amount');d.update(entrust_type='QTY',quantity='.1')
    return d


def detail(order,qty,price,status='FILLED',fee=None):
    result=dict(client_order_id=order['client_order_id'],symbol=order['symbol'],side=order['side'],
                filled_quantity=str(qty),filled_price=str(price),status=status)
    if fee is not None:result['commission']={'actual_commission':str(fee)}
    return result


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.store=Store(Path(self.temp.name)/'live.sqlite3');self.book=LiveBook(self.store)
    def tearDown(self):
        self.store.db.close();self.temp.cleanup()
    def buy(self,amount='20',qty='.1',price='200',order_id='cl-buy'):
        order=proposed(order_id=order_id,amount=amount)
        self.book.reserve('cash',order,'.25',amount)
        self.book.apply_detail(order_id,detail(order,qty,price))
        return order

    def test_fixed_100_capital_40_trail(self):
        r=self.book.observe({})
        self.assertEqual(r,dict(equity='100',peak='100',trigger='60',halted=False))

    def test_position_value_not_account_equity_determines_peak(self):
        self.buy()
        risk=self.book.observe({'SPY':'500'})
        self.assertEqual(dec(risk['equity']),Decimal('129.75'))
        self.assertEqual(dec(risk['trigger']),Decimal('89.75'))

    def test_trailing_halt_is_latched_and_persists_restart(self):
        self.buy()
        self.book.observe({'SPY':'700'})  # equity 149.75
        result=self.book.observe({'SPY':'300'})  # equity 109.75 -> $40 below peak
        self.assertTrue(result['halted'])
        other=LiveBook(self.store)
        other.observe({'SPY':'1000'})
        self.assertTrue(other.state()['halted'])
        self.assertTrue(other.state()['exit_requested'])

    def test_20_entry_limit_and_100_aggregate_reservation(self):
        with self.assertRaisesRegex(LiveError,'20'):self.book.reserve('cash',proposed(amount='21'),'.25','21')
        self.book.change(lambda s:s.update(cash='10'))
        with self.assertRaisesRegex(LiveError,'budget'):self.book.reserve('cash',proposed(),'.25','20')

    def test_one_pending_order_and_idempotent_reserve(self):
        order=proposed()
        self.assertTrue(self.book.reserve('cash',order,'.25','20'))
        self.assertFalse(self.book.reserve('cash',order,'.25','20'))
        with self.assertRaisesRegex(LiveError,'pending'):self.book.reserve('cash',proposed(order_id='cl-two'),'.25','20')
        self.assertEqual(self.book.available(),Decimal('79.75'))

    def test_partial_fills_are_cumulative_and_idempotent(self):
        order=proposed();self.book.reserve('cash',order,'.25','20')
        self.book.apply_detail(order['client_order_id'],detail(order,'.05','200','PARTIAL_FILLED'))
        self.book.apply_detail(order['client_order_id'],detail(order,'.05','200','PARTIAL_FILLED'))
        self.assertEqual(dec(self.book.state()['cash']),Decimal('89.75'))
        self.book.apply_detail(order['client_order_id'],detail(order,'.1','200'))
        self.assertEqual(dec(self.book.state()['cash']),Decimal('79.75'))
        self.assertEqual(dec(self.book.state()['positions']['SPY']['qty']),Decimal('.1'))

    def test_sell_cannot_use_preexisting_or_other_positions(self):
        self.book.bind({'EQUITY':'cash'},{'SPY':'10'})
        with self.assertRaisesRegex(LiveError,'owned'):self.book.reserve('cash',proposed(side='SELL'),'.25','20')
        self.assertEqual(self.book.state()['cash'],'100')

    def test_only_owned_sell_quantity_is_authorized(self):
        self.buy()
        sell=proposed(side='SELL',order_id='cl-sell');sell['quantity']='.2'
        with self.assertRaisesRegex(LiveError,'quantity'):self.book.reserve('cash',sell,'.25','40')

    def test_fee_and_actual_proceeds_update_agent_cash_only(self):
        self.buy()
        sell=proposed(side='SELL',order_id='cl-sell')
        self.book.reserve('cash',sell,'.25','21')
        self.book.apply_detail('cl-sell',detail(sell,'.1','210',fee='.3'))
        self.assertEqual(dec(self.book.state()['cash']),Decimal('100.45'))
        self.assertEqual(dec(self.book.state()['positions']['SPY']['qty']),0)

    def test_unknown_order_retains_reservation_and_blocks_new_order(self):
        self.book.reserve('cash',proposed(),'.25','20');self.book.status('cl-test','UNKNOWN')
        with self.assertRaises(LiveError):self.book.reserve('cash',proposed(order_id='cl-next'),'.25','20')
        self.assertEqual(len(LiveBook(self.store).pending()),1)

    def test_fill_regression_and_wrong_identity_rejected(self):
        order=self.buy()
        with self.assertRaisesRegex(LiveError,'regressed'):self.book.apply_detail(order['client_order_id'],detail(order,'.05','200'))
        bad=detail(order,'.1','200');bad['symbol']='BTCUSD'
        with self.assertRaisesRegex(LiveError,'identity'):self.book.apply_detail(order['client_order_id'],bad)

    def test_bitcoin_cannot_enter_the_live_book(self):
        order=proposed('BTCUSD');order['instrument_type']='CRYPTO'
        with self.assertRaises(AssetPolicyError):self.book.reserve('crypto',order,'.25','20')
        self.assertEqual(self.book.state()['positions'],{})

    def test_accounts_cannot_change_on_restart(self):
        self.book.bind({'EQUITY':'cash'},{})
        with self.assertRaisesRegex(LiveError,'binding'):self.book.bind({'EQUITY':'other'},{})

    def test_actual_wire_payload_cannot_lie_about_reservation(self):
        with self.assertRaises(LiveError):self.book.reserve('cash',proposed(amount='200'),'.25','20')
        with self.assertRaises(LiveError):self.book.reserve('cash',proposed(amount='20'),'.25','10')
        self.assertEqual(self.book.state()['orders'],{})

    def test_live_cash_account_binding_is_enforced(self):
        self.book.bind({'EQUITY':'cash'},{})
        with self.assertRaisesRegex(LiveError,'bound'):self.book.reserve('someone-else',proposed(),'.25','20')

    def test_fee_overrun_latches_halt(self):
        order=proposed();self.book.reserve('cash',order,'.25','20')
        self.book.apply_detail(order['client_order_id'],detail(order,'.2','1000',fee='2'))
        self.assertTrue(self.book.state()['halted'])

    def test_later_fee_finalization_is_applied_without_duplicating_fills(self):
        order=self.buy()
        self.book.apply_detail(order['client_order_id'],detail(order,'.1','200',fee='1'))
        state=self.book.state()
        self.assertEqual(dec(state['cash']),Decimal('79'))
        self.assertEqual(dec(state['positions']['SPY']['qty']),Decimal('.1'))


def current_bars():
    end=datetime.now(UTC)-timedelta(seconds=80)
    return [Bar((end-timedelta(minutes=99-i)).isoformat(),100+i,101+i,99+i,100+i,1000) for i in range(100)]


from evidence_fixtures import StaticEvidence, bundle


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.path=Path(self.temp.name)
        self.store=Store(self.path/'db');self.book=LiveBook(self.store)
        self.broker=MagicMock();self.broker.accounts={'EQUITY':'cash'}
        self.broker.positions.return_value={};self.broker.working.return_value=[]
        self.broker.cash.return_value=Decimal('200')
        self.broker.bars.side_effect=lambda s:current_bars()
        self.broker.quote.return_value={'bid':Decimal('200'),'ask':Decimal('200.10'),'time':datetime.now(UTC).isoformat()}
        self.broker.preview.return_value=Decimal('.25')
        self.broker.submit.side_effect=lambda a,o:{'order_id':'broker','client_order_id':o['client_order_id']}
        self.model=MagicMock();self.model.review.return_value={'allow':True,'reason':'test','evidence_ids':[r['id'] for r in bundle()['items']]}
        self.engine=LiveEngine(self.broker,self.book,self.model,self.path/'STOP',evidence=StaticEvidence())
        self.session=patch('live_agent.equity_session',return_value=True);self.session.start()
    def tearDown(self):
        self.session.stop();self.store.db.close();self.temp.cleanup()

    def owned(self):
        order=proposed(order_id='cl-buy');self.book.reserve('cash',order,'.25','20');self.book.apply_detail('cl-buy',detail(order,'.1','200'))
        self.broker.positions.return_value={'SPY':Decimal('.1')}

    def test_missing_evidence_blocks_new_buy_before_model(self):
        self.engine.evidence=MagicMock()
        self.engine.evidence.get.return_value={}
        self.engine.tick()
        self.broker.submit.assert_not_called()
        self.model.review.assert_not_called()

    def test_missing_evidence_never_blocks_owned_risk_exit(self):
        self.owned();self.book.request_exit()
        self.engine.evidence=MagicMock()
        self.engine.evidence.get.side_effect=RuntimeError('News down')
        self.engine.tick()
        self.assertEqual(self.broker.submit.call_args.args[1]['side'],'SELL')
        self.engine.evidence.get.assert_not_called()

    def test_fabricated_citations_cannot_reach_broker(self):
        from evidence import EvidenceError
        self.model.review.return_value={'allow':True,'reason':'unsupported','evidence_ids':['fake','ids']}
        with self.assertRaises(EvidenceError):self.engine.tick()
        self.broker.submit.assert_not_called()

    def test_evidence_withdrawn_during_preview_blocks_buy(self):
        from evidence import EvidenceError
        def preview(*args):
            self.engine.evidence=MagicMock()
            self.engine.evidence.get.return_value={}
            return Decimal('.25')
        self.broker.preview.side_effect=preview
        with self.assertRaises(EvidenceError):self.engine.tick()
        self.broker.submit.assert_not_called()
        self.assertFalse(self.book.pending())

    def test_buy_audit_keeps_sources_citations_and_market_timestamps(self):
        self.engine.tick()
        rows=[r for r in self.store.events() if r['kind']=='live_decision_evidence']
        self.assertEqual(len(rows),1)
        audit=rows[0]['payload']
        self.assertEqual(audit['symbol'],'SPY')
        self.assertEqual(len(audit['evidence']['items']),2)
        self.assertIn('candle_time',audit['market_data'])
        self.assertIn('submission_quote',audit['market_data'])
        self.assertEqual(audit['client_order_id'],self.broker.submit.call_args.args[1]['client_order_id'])

    def test_readiness_cash_failure_identifies_stage_and_known_field(self):
        self.broker.cash.side_effect=KeyError('settled_cash')
        result=self.engine.check()
        self.assertIn('cash balance failed',result['instruments']['SPY'])
        self.assertIn('settled_cash',result['instruments']['SPY'])
        self.assertFalse(result['ready_for_entries'])
        self.broker.preview.assert_not_called()

    def test_readiness_does_not_disclose_raw_sdk_errors(self):
        self.broker.cash.side_effect=RuntimeError('secret-key-value')
        progress=[]
        result=self.engine.check(progress.append)
        self.assertNotIn('secret-key-value',str(result)+str(progress))
        self.assertIn('cash balance failed',result['instruments']['SPY'])

    def test_closed_market_is_reported_before_balance_requests(self):
        with patch('live_agent.equity_session',return_value=False):
            result=self.engine.check()
        self.assertTrue(all('regular market hours' in v for v in result['instruments'].values()))
        self.broker.cash.assert_not_called()
        self.broker.preview.assert_not_called()

    def test_readiness_emits_safe_stage_progress_without_orders(self):
        progress=[]
        result=self.engine.check(progress.append)
        self.assertTrue(result['ready_for_entries'])
        self.assertTrue(any('local' in step.lower() or 'LM Studio' in step for step in progress))
        self.assertTrue(any('order preview' in step for step in progress))
        self.broker.submit.assert_not_called()

    def test_live_entry_is_budgeted_and_not_assumed_filled(self):
        self.engine.tick()
        order=self.broker.submit.call_args.args[1]
        self.assertEqual(order['total_cash_amount'],'20.00')
        self.assertEqual(order['entrust_type'],'AMOUNT')
        self.assertEqual(self.book.state()['cash'],'100')
        self.assertEqual(len(self.book.pending()),1)

    def test_model_failure_cannot_submit_entry(self):
        self.model.review.side_effect=TimeoutError()
        with self.assertRaises(TimeoutError):self.engine.tick()
        self.broker.submit.assert_not_called()

    def test_invalid_model_boolean_is_rejected(self):
        self.model.review.return_value={'allow':'true','reason':'test'}
        with self.assertRaisesRegex(LiveError,'model'):self.engine.tick()
        self.broker.submit.assert_not_called()

    def test_stop_and_risk_exit_never_consult_model(self):
        self.owned();(self.path/'STOP').touch();self.model.review.side_effect=TimeoutError()
        self.engine.tick()
        order=self.broker.submit.call_args.args[1]
        self.assertEqual(order['side'],'SELL');self.assertEqual(order['quantity'],'0.1')
        self.model.review.assert_not_called()

    def test_trailing_stop_exits_only_agent_owned_quantity(self):
        self.owned();self.book.observe({'SPY':'1000'})
        self.engine.tick()  # quoted 200 -> more than $40 below peak
        self.assertTrue(self.book.state()['halted'])
        order=self.broker.submit.call_args.args[1]
        self.assertEqual(order['side'],'SELL');self.assertEqual(dec(order['quantity']),Decimal('.1'))

    def test_external_inventory_mismatch_prevents_orders(self):
        self.broker.positions.return_value={'SPY':Decimal('10')}
        self.engine.tick();self.broker.submit.assert_not_called()

    def test_external_order_never_canceled(self):
        self.broker.working.return_value=[('crypto',{'symbol':'BTCUSD','client_order_id':'external'})]
        self.engine.tick();self.broker.cancel_owned.assert_not_called();self.broker.submit.assert_not_called()

    def test_ambiguous_submission_not_retried(self):
        self.broker.submit.side_effect=TimeoutError()
        with self.assertRaisesRegex(LiveError,'unknown'):self.engine.tick()
        self.broker.detail.side_effect=LiveError('Not yet found')
        with self.assertRaises(LiveError):self.engine.tick()
        self.assertEqual(self.broker.submit.call_count,1)

    def test_old_pending_order_cancelled_then_waits_for_confirmation(self):
        self.engine.tick()
        order_id=next(iter(self.book.pending()));record=self.book.pending()[order_id]
        self.book.change(lambda s:s['orders'][order_id].update(created=(datetime.now(UTC)-timedelta(minutes=3)).isoformat()))
        self.broker.detail.return_value=detail(record['order'],0,0,'SUBMITTED')
        self.engine.tick()
        self.broker.cancel_owned.assert_called_once()
        self.assertEqual(self.broker.submit.call_count,1)

    def test_risk_exit_survives_candle_data_outage(self):
        self.owned();self.book.request_exit();self.broker.bars.side_effect=RuntimeError()
        self.engine.tick()
        self.assertEqual(self.broker.submit.call_args.args[1]['side'],'SELL')

    def test_invalid_model_configuration_cannot_block_restart_exit(self):
        self.owned();self.book.request_exit()
        with patch('live_agent.LocalModel',side_effect=ValueError('invalid model URL')) as model:
            restarted=LiveEngine(self.broker,self.book,stop_file=self.path/'STOP')
            restarted.tick()
            model.assert_not_called()
        self.assertEqual(self.broker.submit.call_args.args[1]['side'],'SELL')

    def test_readiness_reports_funding_without_duplicate_per_symbol_reads(self):
        self.broker.last_cash_diagnostics={'EQUITY':{'reported_cash_balance':'200','broker_eligible_cash':'200'}}
        result=self.engine.check()
        self.assertEqual(result['funding']['EQUITY']['broker_eligible_cash'],'200')
        self.broker.cash.assert_called_once_with('EQUITY')
        self.broker.submit.assert_not_called()

    def test_readiness_check_never_submits_or_cancels(self):
        result=self.engine.check()
        self.assertTrue(result['ready_for_entries'])
        self.broker.submit.assert_not_called();self.broker.cancel_owned.assert_not_called()

    def test_end_to_end_fill_peak_trail_exit_and_restart(self):
        self.engine.tick()
        buy_id=next(iter(self.book.pending()));buy=self.book.pending()[buy_id]['order']
        self.broker.detail.return_value=detail(buy,'.1','200')
        self.broker.positions.return_value={'SPY':Decimal('.1')}
        self.engine.tick()
        self.assertEqual(dec(self.book.state()['cash']),Decimal('79.75'))
        self.broker.quote.return_value={'bid':Decimal('600'),'ask':Decimal('600.1')}
        self.engine.tick()
        self.assertEqual(dec(self.book.state()['peak']),Decimal('139.75'))
        self.broker.quote.return_value={'bid':Decimal('200'),'ask':Decimal('200.1')}
        self.engine.tick()
        sell_id=next(iter(self.book.pending()));sell=self.book.pending()[sell_id]['order']
        self.assertEqual(sell['side'],'SELL')
        self.broker.detail.return_value=detail(sell,'.1','200')
        self.broker.positions.return_value={}
        self.engine.tick()
        restarted=LiveBook(self.store)
        self.assertTrue(restarted.state()['halted'])
        self.assertEqual(dec(restarted.state()['cash']),Decimal('99.50'))
        self.assertEqual(self.broker.submit.call_count,2)

    def test_four_entry_daily_limit_not_a_reset_of_trailing_peak(self):
        self.book.change(lambda s:s.update(entry_day=datetime.now(UTC).date().isoformat(),entry_count=4,peak='110'))
        with self.assertRaisesRegex(LiveError,'Daily'):self.engine.tick()
        self.broker.submit.assert_not_called()
        self.assertEqual(self.book.state()['peak'],'110')

    def test_existing_holdings_are_never_adopted_after_restart(self):
        self.book.change(lambda s:s['baseline'].update(SPY='2',QQQ='3',IWM='4'))
        self.broker.positions.return_value={'SPY':Decimal(2),'QQQ':Decimal(3),'IWM':Decimal(4)}
        self.engine.tick()
        self.broker.submit.assert_not_called()
        self.assertEqual(self.book.state()['positions'],{})


class AdapterTests(unittest.TestCase):
    def test_model_settings_loader_does_not_import_sandbox_keys(self):
        with tempfile.TemporaryDirectory() as d:
            folder=Path(d)
            (folder/'.env').write_text('LM_STUDIO_MODEL=test-model\nWEBULL_APP_KEY=paper-example\n')
            with patch('live_agent.ROOT',folder),patch.dict(os.environ,{},clear=True):
                load_model_settings()
                self.assertEqual(os.environ['LM_STUDIO_MODEL'],'test-model')
                self.assertNotIn('WEBULL_APP_KEY',os.environ)

    def test_same_folder_single_runner_lock(self):
        with tempfile.TemporaryDirectory() as d,patch('live_agent.ROOT',Path(d)):
            with SingleRunner():
                with self.assertRaisesRegex(LiveError,'Another'): 
                    with SingleRunner():pass

    def test_crypto_order_payload_cannot_exceed_entry_limit(self):
        order,_=entry_order('ETHUSD',{'ask':Decimal('2000')},20)
        order['quantity']='1'
        with self.assertRaisesRegex(LiveError,'20'):validate_live_order(order)

    def test_quote_freshness_and_spread(self):
        now=datetime.now(UTC)
        base=dict(symbol='SPY',bid='100',ask='100.1',last_trade_time=int(now.timestamp()*1000))
        self.assertEqual(parse_quote([base],'SPY',now)['bid'],Decimal('100'))
        with self.assertRaisesRegex(LiveError,'stale'):parse_quote([dict(base,last_trade_time=1)],'SPY',now)
        with self.assertRaisesRegex(LiveError,'spread'):parse_quote([dict(base,ask='110')],'SPY',now)

    def test_crypto_entry_is_fractional_limit_and_never_btc(self):
        order,cost=entry_order('ETHUSD',{'ask':Decimal('2000')},Decimal('20'))
        self.assertEqual(order['order_type'],'LIMIT');self.assertLessEqual(cost,20)
        self.assertGreater(dec(order['quantity']),0)
        with self.assertRaises((KeyError,AssetPolicyError)):entry_order('BTCUSD',{'ask':Decimal('100')},20)

    def test_existing_bitcoin_is_not_valued_or_returned_as_owned_inventory(self):
        trade,data=MagicMock(),MagicMock()
        res=MagicMock();res.status_code=200
        res.json.return_value=[dict(account_id='cash',account_type='CASH',account_class='INDIVIDUAL_CASH'),dict(account_id='crypto',account_class='CRYPTO')]
        trade.account_v2.get_account_list.return_value=res
        position=MagicMock();position.status_code=200
        position.json.return_value=[dict(symbol='BTCUSD',quantity='not-even-parsed',last_price='not-read')]
        trade.account_v2.get_account_position.return_value=position
        broker=WebullLive(trade,data)
        self.assertEqual(broker.positions(),{})
        trade.order_v3.place_order.assert_not_called()

    def test_non_agent_cancel_is_blocked(self):
        broker=WebullLive.__new__(WebullLive);broker.accounts={'EQUITY':'cash'};broker.trade=MagicMock()
        with self.assertRaises(LiveError):broker.cancel_owned('cash','external',proposed(order_id='external'))
        broker.trade.order_v3.cancel_order.assert_not_called()



class LinkedFundingTests(unittest.TestCase):
    def setUp(self):
        self.trade=MagicMock()
        accounts=MagicMock(status_code=200)
        accounts.json.return_value=[
            dict(account_id='cash-private-id',account_type='CASH',account_class='INDIVIDUAL_CASH'),
            dict(account_id='crypto-private-id',account_class='CRYPTO')]
        self.trade.account_v2.get_account_list.return_value=accounts
        self.rows={
            'cash-private-id':{'currency':'USD','cash_balance':'200','settled_cash':'200','buying_power':'200'},
            'crypto-private-id':{'currency':'USD','cash_balance':'0','buying_power':'200'}}
        def read(account):
            res=MagicMock(status_code=200)
            res.json.return_value={'account_currency_assets':[self.rows[account]],
                                   'total_net_liquidation_value':'9999999','private_field':'do-not-print'}
            return res
        self.trade.account_v2.get_account_balance.side_effect=read
        self.broker=WebullLive(self.trade,MagicMock())
        self.sleep=patch('live_broker.time.sleep');self.sleep.start()
    def tearDown(self):
        self.sleep.stop()

    def test_linked_crypto_zero_cash_positive_buying_power_uses_real_cash_cap(self):
        self.assertEqual(self.broker.cash('CRYPTO'),Decimal('200'))
        details=self.broker.last_cash_diagnostics['CRYPTO']
        self.assertEqual(details['reported_cash_balance'],'0')
        self.assertEqual(details['broker_eligible_cash'],'200')
        self.assertIn('settled_brokerage_cash',details['method'])
        self.trade.order_v3.place_order.assert_not_called()

    def test_positive_crypto_buying_power_is_required(self):
        self.rows['crypto-private-id']['buying_power']='0'
        self.assertEqual(self.broker.cash('CRYPTO'),0)
        self.trade.account_v2.get_account_balance.assert_called_once_with('crypto-private-id')

    def test_linked_funds_are_limited_by_settled_cash(self):
        self.rows['cash-private-id']['settled_cash']='7'
        self.assertEqual(self.broker.cash('CRYPTO'),Decimal('7'))

    def test_linked_funds_are_limited_by_brokerage_buying_power(self):
        self.rows['cash-private-id']['buying_power']='9'
        self.assertEqual(self.broker.cash('CRYPTO'),Decimal('9'))

    def test_linked_funds_are_limited_by_crypto_buying_power(self):
        self.rows['crypto-private-id']['buying_power']='12'
        self.assertEqual(self.broker.cash('CRYPTO'),Decimal('12'))

    def test_separate_crypto_cash_is_not_added_to_brokerage_cash(self):
        self.rows['crypto-private-id']['cash_balance']='30'
        self.assertEqual(self.broker.cash('CRYPTO'),Decimal('30'))
        self.trade.account_v2.get_account_balance.assert_called_once_with('crypto-private-id')

    def test_negative_crypto_cash_does_not_enable_shared_fallback(self):
        self.rows['crypto-private-id']['cash_balance']='-2'
        self.assertEqual(self.broker.cash('CRYPTO'),0)
        self.trade.account_v2.get_account_balance.assert_called_once_with('crypto-private-id')

    def test_missing_buying_power_is_not_replaced_by_total_equity(self):
        del self.rows['crypto-private-id']['buying_power']
        with self.assertRaises(KeyError):self.broker.cash('CRYPTO')
        self.assertNotIn('CRYPTO',self.broker.last_cash_diagnostics)

    def test_missing_settled_cash_blocks_linked_fallback(self):
        del self.rows['cash-private-id']['settled_cash']
        with self.assertRaises(KeyError):self.broker.cash('CRYPTO')
        self.assertNotIn('CRYPTO',self.broker.last_cash_diagnostics)

    def test_bitcoin_holdings_and_net_asset_values_never_fund_the_calculation(self):
        self.rows['crypto-private-id'].update(market_value='9999999',net_liquidation_value='9999999')
        self.rows['cash-private-id'].update(cash_balance='10',settled_cash='5',buying_power='1000')
        self.assertEqual(self.broker.cash('CRYPTO'),Decimal('5'))
        self.trade.account_v2.get_account_position.assert_not_called()

    def test_brokerage_settlement_rule_is_preserved(self):
        self.rows['cash-private-id']['settled_cash']='40'
        self.assertEqual(self.broker.cash('EQUITY'),Decimal('40'))

    def test_report_only_exposes_selected_usd_fields(self):
        self.broker.cash('CRYPTO')
        text=str(self.broker.last_cash_diagnostics)
        for private in ('cash-private-id','crypto-private-id','do-not-print','net_liquidation'):
            self.assertNotIn(private,text)

    def test_linked_calculation_never_invents_a_cash_account(self):
        del self.broker.accounts['EQUITY']
        with self.assertRaisesRegex(LiveError,'unavailable'):self.broker.cash('CRYPTO')

    def test_both_zero_balances_stay_zero(self):
        self.rows['cash-private-id'].update(cash_balance='0',settled_cash='0',buying_power='0')
        self.assertEqual(self.broker.cash('CRYPTO'),0)


if __name__=='__main__':unittest.main()
