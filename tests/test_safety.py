import sys
from pathlib import Path
import tempfile
import threading
from dataclasses import asdict
import unittest
from unittest.mock import MagicMock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from core import Limits
from safety import AssetPolicyError, assert_instrument_allowed, assert_order_allowed, guarded_place_orders, agent_owned_positions
from store import Store
from webull_bridge import WebullPaper


def order(symbol='SPY', side='BUY', instrument_type='EQUITY'):
    return dict(symbol=symbol, side=side, instrument_type=instrument_type, combo_type='NORMAL')


class BitcoinPolicyTests(unittest.TestCase):
    def test_bitcoin_aliases_are_blocked_for_both_sides(self):
        for symbol in ['BTC','BTCUSD','BTC/USDT','BTC-USDC','XBTUSD','WBTC','cbBTC','tBTC','Bitcoin','BTCZ6','ＢＴＣＵＳＤ']:
            for side in ['BUY','SELL']:
                with self.subTest(symbol=symbol, side=side), self.assertRaises(AssetPolicyError):
                    assert_order_allowed(order(symbol,side,'CRYPTO'))

    def test_unknown_bitcoin_funds_and_derivatives_cannot_bypass_allowlist(self):
        for symbol in ['IBIT','FBTC','BITO','SPY270115C00500000','NEW_UNKNOWN_FUND']:
            with self.subTest(symbol=symbol), self.assertRaises(AssetPolicyError):
                assert_instrument_allowed(symbol,'EQUITY')

    def test_bitcoin_in_nested_underlying_is_blocked(self):
        proposed=order()
        proposed['metadata']={'underlying_symbol':'BTCUSD'}
        with self.assertRaises(AssetPolicyError):assert_order_allowed(proposed)

    def test_bitcoin_settlement_or_quote_currency_is_blocked(self):
        for field in ['base_currency','quote_currency','quote_asset','underlying','settlement_currency','settlement_asset']:
            proposed=order();proposed[field]='BTC'
            with self.subTest(field=field), self.assertRaises(AssetPolicyError):assert_order_allowed(proposed)

    def test_entire_mixed_batch_blocked_before_any_broker_write(self):
        api=MagicMock()
        with self.assertRaises(AssetPolicyError):
            guarded_place_orders(api,'test',[order(),order('BTCUSD','SELL','CRYPTO')])
        api.place_order.assert_not_called()

    def test_only_approved_instruments_pass(self):
        api=MagicMock()
        orders=[order('SPY'),order('QQQ','SELL'),order('IWM')]
        guarded_place_orders(api,'test',orders)
        api.place_order.assert_called_once_with('test',orders)

    def test_preexisting_bitcoin_is_not_agent_risk_valuation_input(self):
        btc=dict(symbol='BTCUSD',instrument_type='CRYPTO',quantity='123',agent_owned=False)
        spy=dict(symbol='SPY',instrument_type='EQUITY',quantity='1',agent_owned=True)
        self.assertEqual(agent_owned_positions([btc,spy]),[spy])
        self.assertEqual(btc['quantity'],'123')

    def test_agent_cannot_claim_ownership_of_bitcoin(self):
        with self.assertRaises(AssetPolicyError):
            agent_owned_positions([dict(symbol='BTCUSD',instrument_type='CRYPTO',agent_owned=True)])

    def test_broker_submission_boundary_blocks_bitcoin_even_if_config_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            store=Store(Path(directory)/'test.sqlite3')
            try:
                trade,data=MagicMock(),MagicMock()
                bridge=WebullPaper(store,dict(symbol='SPY',limits=asdict(Limits())),threading.Event(),trade,data)
                bridge.symbol='BTCUSD'
                for side in ['buy','sell']:
                    with self.subTest(side=side), self.assertRaises(AssetPolicyError):
                        bridge.submit(side,1,100,'test-time','test')
                trade.order_v3.place_order.assert_not_called()
                self.assertEqual(store.uncertain(),[])
            finally:
                store.db.close()


if __name__=='__main__':
    unittest.main()
