"""Narrow official-SDK production adapter. No transfers, margin, BTC, or derivatives."""
from __future__ import annotations

import logging
from datetime import datetime, timezone, timedelta
from decimal import Decimal

from core import Bar, timestamp, validate_bars
from live_book import dec, LiveError, validate_live_order
from preflight import ROOT, credentials
from safety import assert_instrument_allowed, guarded_place_orders, assert_order_allowed, bitcoin_related
from webull_bridge import flatten_orders

UTC=timezone.utc
UNIVERSE={'SPY':'EQUITY','QQQ':'EQUITY','IWM':'EQUITY','ETHUSD':'CRYPTO','SOLUSD':'CRYPTO'}


def response(res):
    if res.status_code!=200:
        raise LiveError(f'Webull HTTP {res.status_code}; request not verified. Raw response omitted.')
    return res.json()


def create_live_clients(prompt=False):
    try:
        from webull.core.client import ApiClient
        from webull.trade.trade_client import TradeClient
        from webull.data.data_client import DataClient
    except ImportError:
        raise LiveError('Run install-webull.bat first') from None
    key,secret=credentials('live',prompt)
    api=ApiClient(key,secret,'us',connect_timeout=5,timeout=12,auto_retry=False,
                  verify=True,token_check_duration_seconds=120)
    api.add_endpoint('us','api.webull.com')
    folder=ROOT/'conf'/'live'
    folder.mkdir(parents=True,exist_ok=True)
    api.set_token_dir(str(folder))
    silent=logging.getLogger('candlepilot.live.silent')
    silent.handlers=[logging.NullHandler()];silent.propagate=False
    api.set_logger(silent);api._stream_logger_set=True
    return TradeClient(api),DataClient(api)


def parse_quote(payload,symbol,now=None):
    now=now or datetime.now(UTC)
    if not isinstance(payload,list):raise LiveError('Unknown market snapshot schema')
    matches=[p for p in payload if p.get('symbol')==symbol]
    if len(matches)!=1:raise LiveError('Requested quote missing or ambiguous')
    p=matches[0]
    age=(now-timestamp(p.get('last_trade_time'))).total_seconds()
    if not -2<=age<=30:raise LiveError('Quote is stale/future; no live order')
    bid,ask=dec(p['bid']),dec(p['ask'])
    if not 0<bid<=ask:raise LiveError('Invalid bid/ask snapshot')
    if (ask-bid)/ask>Decimal('.005'):raise LiveError('Bid/ask spread exceeds 0.5%; no live order')
    return dict(bid=bid,ask=ask,time=timestamp(p['last_trade_time']).isoformat())


class WebullLive:
    def __init__(self,trade,data):
        self.trade,self.data=trade,data
        rows=response(trade.account_v2.get_account_list())
        if not isinstance(rows,list):raise LiveError('Unknown account-list response')
        cash=[a for a in rows if a.get('account_class')=='INDIVIDUAL_CASH' and a.get('account_type')=='CASH']
        crypto=[a for a in rows if a.get('account_class')=='CRYPTO']
        if len(cash)!=1 or len(crypto)>1:raise LiveError('Expected one Individual Cash account and at most one Crypto account')
        self.accounts={'EQUITY':cash[0]['account_id']}
        if crypto:self.accounts['CRYPTO']=crypto[0]['account_id']

    def kind(self,symbol):
        kind=UNIVERSE.get(symbol)
        assert_instrument_allowed(symbol,kind)
        if kind not in self.accounts:raise LiveError('Account for this instrument is unavailable')
        return kind

    def quote(self,symbol):
        kind=self.kind(symbol)
        if kind=='EQUITY':r=self.data.market_data.get_snapshot([symbol],'US_ETF')
        else:r=self.data.crypto_market_data.get_crypto_snapshot([symbol],'US_CRYPTO')
        return parse_quote(response(r),symbol)

    def bars(self,symbol):
        kind=self.kind(symbol)
        if kind=='EQUITY':
            raw=response(self.data.market_data.get_batch_history_bar([symbol],'US_ETF','M1',count=120,
                         real_time_required=True,trading_sessions='RTH',adjust_type='NO_ADJ'))
            rows=raw.get('result') if isinstance(raw,dict) else None
        else:
            rows=response(self.data.crypto_market_data.get_crypto_history_bar([symbol],'US_CRYPTO','M1',count=120,real_time_required=True))
        if not isinstance(rows,list):raise LiveError('Unknown historical-candle schema')
        groups=[g for g in rows if g.get('symbol')==symbol]
        if len(groups)!=1:raise LiveError('Requested candle series missing')
        now=datetime.now(UTC)
        bars=[]
        for b in groups[0].get('result',[]):
            dt=timestamp(b['time'])
            if dt+timedelta(seconds=63)<=now:
                bars.append(Bar(dt.isoformat(),*(float(dec(b[k])) for k in ['open','high','low','close']),float(dec(b.get('volume',0)))))
        bars.sort(key=lambda b:timestamp(b.time))
        validate_bars(bars)
        if not 63<=(now-timestamp(bars[-1].time)).total_seconds()<=150:raise LiveError('Completed candle is stale; entry blocked')
        return bars

    def positions(self):
        result={}
        for kind,account in self.accounts.items():
            rows=response(self.trade.account_v2.get_account_position(account))
            if not isinstance(rows,list):raise LiveError('Unknown positions response')
            for p in rows:
                symbol=p.get('symbol','')
                # Existing BTC is ignored: never valued, marked, adopted, or sold.
                if not symbol or bitcoin_related(symbol) or symbol not in UNIVERSE:continue
                if UNIVERSE[symbol]!=kind:continue
                qty=dec(p['quantity'])
                if qty<0:raise LiveError('Short exposure detected in an approved symbol; no live automation')
                result[symbol]=result.get(symbol,Decimal(0))+qty
        return result

    def cash(self,kind):
        raw=response(self.trade.account_v2.get_account_balance(self.accounts[kind]))
        if not isinstance(raw,dict):raise LiveError('Unknown balance response')
        rows=[a for a in raw.get('account_currency_assets',[]) if a.get('currency')=='USD']
        if len(rows)!=1:raise LiveError('USD spendable-cash ledger unavailable')
        a=rows[0]
        if kind=='EQUITY':
            return max(Decimal(0),min(dec(a['cash_balance']),dec(a['settled_cash']),dec(a['buying_power'])))
        # Do not assume crypto shares brokerage cash. Use only cash reported
        # for this crypto account. Zero means fund/link it and verify separately.
        return max(Decimal(0),min(dec(a['cash_balance']),dec(a['buying_power'])))

    def working(self):
        result=[]
        for kind,account in self.accounts.items():
            for order in flatten_orders(response(self.trade.order_v3.list_order_open(account))):
                result.append((account,order))
        return result

    def preview(self,account,order):
        assert_order_allowed(order)
        result=response(self.trade.order_v3.preview_order(account,[order]))
        if not isinstance(result,dict):raise LiveError('Unknown preview response')
        fee=dec(result['estimated_transaction_fee'])
        if fee<0 or fee>Decimal('.50'):raise LiveError('Preview fee exceeds the live entry fee ceiling')
        return max(Decimal('.25'),fee*2)

    def submit(self,account,order):
        validate_live_order(order)
        self.kind(order['symbol'])
        if self.accounts[order['instrument_type']]!=account:raise LiveError('Order/account mismatch')
        return response(guarded_place_orders(self.trade.order_v3,account,[order]))

    def detail(self,account,oid):
        group=response(self.trade.order_v3.get_order_detail(account,oid))
        rows=group.get('orders') if isinstance(group,dict) else None
        if not isinstance(rows,list):raise LiveError('Unknown order-detail schema')
        matches=[o for o in rows if o.get('client_order_id')==oid]
        if len(matches)!=1:raise LiveError('Owned order cannot be located; do not resubmit')
        return matches[0]

    def cancel_owned(self,account,oid,order):
        assert_order_allowed(order)
        if self.accounts.get(order['instrument_type'])!=account:
            raise LiveError('Cancellation/account mismatch')
        if order.get('client_order_id')!=oid or not oid.startswith('cl'):
            raise LiveError('Cannot cancel a non-agent order')
        return response(self.trade.order_v3.cancel_order(account,oid))
