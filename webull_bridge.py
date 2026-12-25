"""Official Webull SDK adapter. Sandbox-only, dedicated US cash account.

No live endpoint, bank transfer API, derivatives, or model-generated order payloads.
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from core import Bar, Limits, signal, timestamp, validate_bars
from model import LocalModel
from safety import assert_instrument_allowed, guarded_place_orders

SANDBOX = 'api.sandbox.webull.com'
UTC=timezone.utc


def number(value):
    value=float(value)
    if not math.isfinite(value):
        raise ValueError('Non-finite broker value; operation blocked')
    return value


def response_json(response):
    if response.status_code!=200:
        raise ValueError(f'Webull returned HTTP {response.status_code}. Check sandbox permissions/data subscription. No response credentials logged.')
    return response.json()


def parse_bars(data, symbol, now=None):
    now=now or datetime.now(UTC)
    if not isinstance(data,dict) or not isinstance(data.get('result'),list):
        raise ValueError('Unexpected Webull bar response; no trading')
    matches=[x for x in data['result'] if x.get('symbol')==symbol]
    if len(matches)!=1 or not isinstance(matches[0].get('result'),list):
        raise ValueError('Webull did not return exactly one requested symbol')
    bars=[]
    for row in matches[0]['result']:
        dt=timestamp(row['time'])
        # Minute timestamps denote interval starts. Leave 3 seconds for finalization.
        if dt+timedelta(seconds=63)<=now:
            bars.append(Bar(dt.isoformat(),*(number(row[k]) for k in ['open','high','low','close','volume'])))
    bars.sort(key=lambda b:timestamp(b.time))
    return validate_bars(bars)


def flatten_orders(data):
    if not isinstance(data,dict) or not isinstance(data.get('data'),list):
        raise ValueError('Unexpected Webull open-order response; trading blocked')
    if data.get('pagination_key'):
        raise ValueError('Too many working orders for this dedicated-account prototype')
    orders=[]
    for group in data['data']:
        if not isinstance(group.get('orders'),list):
            raise ValueError('Unknown Webull order schema; trading blocked')
        orders.extend(group['orders'])
    return orders


def balances(data):
    if data.get('total_asset_currency')!='USD':
        raise ValueError('Only USD accounts are supported')
    equity=number(data['total_net_liquidation_value'])
    if equity<=0:
        raise ValueError('Account equity must be positive')
    assets=[a for a in data['account_currency_assets'] if a.get('currency')=='USD']
    if len(assets)!=1:
        raise ValueError('Expected one USD cash ledger')
    # Never infer available funds from leveraged buying power.
    cash=min(number(assets[0]['cash_balance']),number(assets[0]['settled_cash']),number(assets[0]['buying_power']))
    return equity,max(0,cash),number(data['total_day_profit_loss'])


class WebullPaper:
    def __init__(self,store,config,stop,trade=None,data=None):
        self.store,self.config,self.stop=store,config,stop
        self.symbol=config['symbol']
        self.limits=Limits(**config['limits'])
        self.account=os.getenv('WEBULL_ACCOUNT_ID','')
        self.key='webull_risk:'+self.account
        self.api=None
        if trade is not None and data is not None:  # dependency injection for offline tests
            self.trade,self.data=trade,data
            return
        if not os.getenv('WEBULL_APP_KEY') or not os.getenv('WEBULL_APP_SECRET'):
            raise ValueError('Add SANDBOX App Key and App Secret to .env and restart')
        try:
            from webull.core.client import ApiClient
            from webull.trade.trade_client import TradeClient
            from webull.data.data_client import DataClient
        except ImportError:
            raise ValueError('Run install-webull.bat to install the official Webull SDK') from None
        api=ApiClient(os.environ['WEBULL_APP_KEY'],os.environ['WEBULL_APP_SECRET'],'us',
                      connect_timeout=5,timeout=15,auto_retry=False,verify=True,
                      token_check_duration_seconds=30)
        api.add_endpoint('us',SANDBOX)
        # Prevent the SDK's default verbose HTTP logging of authentication material.
        null=logging.getLogger('candlepilot.webull.silent')
        null.handlers=[logging.NullHandler()]
        null.propagate=False
        api.set_logger(null)
        api._stream_logger_set=True
        self.api=api
        self.trade,self.data=TradeClient(api),DataClient(api)

    def accounts(self):
        rows=response_json(self.trade.account_v2.get_account_list())
        if not isinstance(rows,list):
            raise ValueError('Unexpected Webull account list')
        return rows

    def verify_account(self):
        if not self.account:
            raise ValueError('Set WEBULL_ACCOUNT_ID to the SANDBOX Individual Cash account ID, then restart')
        match=[a for a in self.accounts() if a.get('account_id')==self.account]
        if len(match)!=1 or match[0].get('account_type')!='CASH' or match[0].get('account_class')!='INDIVIDUAL_CASH':
            raise ValueError('Use a dedicated SANDBOX Individual Cash account. Other account types are blocked.')

    def check(self):
        rows=self.accounts()
        result={'endpoint':SANDBOX,'accounts':[{k:a.get(k) for k in ('account_id','account_type','account_class','account_label')} for a in rows],
                'message':'Sandbox reachable. Copy the Individual Cash Account ID into .env and restart.'}
        if self.account:
            self.verify_account()
            result['message']='Sandbox account verified. Data access still requires a separate check.'
        return result

    def bars(self,completed_only=True):
        # Latest 1-minute regular-session bars; explicitly unadjusted for intraday fills.
        result=response_json(self.data.market_data.get_batch_history_bar(
            [self.symbol],'US_ETF','M1',count=1200,real_time_required=True,
            trading_sessions='RTH',adjust_type='NO_ADJ'))
        return parse_bars(result,self.symbol)

    def reconcile(self):
        for oid in self.store.uncertain():
            try:
                detail=response_json(self.trade.order_v3.get_order_detail(self.account,oid))
            except Exception:
                raise ValueError('An earlier submission has an uncertain outcome. Check Webull and reconcile before continuing; no automatic resubmission.') from None
            orders=detail.get('orders') if isinstance(detail,dict) else None
            if not isinstance(orders,list) or not any(o.get('client_order_id')==oid for o in orders):
                raise ValueError('Cannot reconcile an earlier order. Agent remains blocked; inspect Webull.')
            self.store.finish(oid,'observed')
            self.store.log('reconciled',{'client_order_id':oid})

    def submit(self, side, qty, price, bar_time, reason):
        assert_instrument_allowed(self.symbol, 'EQUITY')
        if self.stop.is_set():
            return {'action':'paused','reason':'Submission paused'}
        if side not in ('buy','sell') or self.symbol not in ('SPY','QQQ','IWM') or type(qty) is not int or qty<=0 or not math.isfinite(price) or price<=0:
            raise ValueError('Invalid order; blocked')
        oid='cp'+hashlib.sha256(f'{self.account}|{self.symbol}|{bar_time}|{side}'.encode()).hexdigest()[:30]
        # Limit, DAY, regular hours. Fill is never assumed from submission acceptance.
        order=dict(combo_type='NORMAL',client_order_id=oid,symbol=self.symbol,
                   instrument_type='EQUITY',market='US',order_type='LIMIT',
                   limit_price=f'{price:.2f}',quantity=str(qty),support_trading_session='CORE',
                   side=side.upper(),time_in_force='DAY',entrust_type='QTY')
        if not self.store.reserve(oid,order):
            return {'action':'hold','reason':'This candle/order intent was already processed'}
        if self.stop.is_set():
            self.store.finish(oid,'not_sent')
            return {'action':'paused','reason':'Submission paused'}
        try:
            response=response_json(guarded_place_orders(self.trade.order_v3,self.account,[order]))
            if not isinstance(response,dict) or response.get('client_order_id')!=oid or not response.get('order_id'):
                raise ValueError('Unrecognized order acknowledgement')
        except Exception:
            self.store.finish(oid,'unknown')
            raise ValueError('Order outcome uncertain. Agent paused; inspect Webull. It will not blindly retry.') from None
        self.store.finish(oid,'acknowledged')
        self.store.log('sandbox_order',dict(order,reason=reason,status='acknowledged; fill not assumed'))
        return {'action':side,'reason':f'Webull SANDBOX limit order submitted ({qty} shares). '+reason}

    def tick(self):
        now=datetime.now(UTC)
        eastern=now.astimezone(ZoneInfo('America/New_York'))
        minute=eastern.hour*60+eastern.minute
        if eastern.weekday()>=5 or not 575<=minute<950:  # 09:35–15:50 ET
            return {'action':'hold','reason':'Outside sandbox automation window: weekdays 09:35–15:50 Eastern'}
        self.verify_account()
        self.reconcile()
        equity,cash,day_pnl=balances(response_json(self.trade.account_v2.get_account_balance(self.account)))
        positions=response_json(self.trade.account_v2.get_account_position(self.account))
        if not isinstance(positions,list):
            raise ValueError('Unknown positions response; trading blocked')
        active=[]
        for p in positions:
            qty=number(p['quantity'])
            if qty:
                if p.get('symbol')!=self.symbol or p.get('instrument_type')!='EQUITY' or qty<0 or not qty.is_integer():
                    raise ValueError('Dedicated account must contain only whole-share long positions in the configured symbol')
                active.append(p)
        if len(active)>1:
            raise ValueError('Multiple position records are unsupported; no new submissions')
        position=active[0] if active else None
        qty=int(number(position['quantity'])) if position else 0
        working=flatten_orders(response_json(self.trade.order_v3.list_order_open(self.account)))
        risk=self.store.get(self.key,{'peak':equity,'halted':False,'last_bar':'','entry_bar':'','entry_time':''})
        risk['peak']=max(risk['peak'],equity)
        # Risk budget uses the smaller configured capital cap, not the sandbox's large default balance.
        capital=min(self.limits.initial_cash,equity)
        if equity<=risk['peak']-capital*self.limits.drawdown:
            risk['halted']=True
        daily_block=day_pnl<=-capital*self.limits.daily_loss
        self.store.set(self.key,risk)
        self.store.set('webull_snapshot',dict(time=now.isoformat(),symbol=self.symbol,equity=equity,
                                             settled_available_cash=cash,day_pnl=day_pnl,
                                             position_shares=qty,working_orders=len(working),
                                             drawdown_halted=risk['halted'],daily_entry_block=daily_block,
                                             note='Sandbox values, not real money. Risk history persists across restarts.'))
        if working:
            # Do not overlap entries/exits, including partially filled orders.
            # Old working orders are not automatically canceled or replaced.
            return {'action':'hold','reason':'Working Webull order exists; waiting. Manage stale orders in Webull.'}
        bars=self.bars()
        last=bars[-1]
        age=(now-timestamp(last.time)).total_seconds()
        if not 63<=age<=180:
            raise ValueError('Webull completed candle is stale/future. No orders. Delayed sandbox data may require replay instead.')
        if last.time==risk['last_bar']:
            return {'action':'hold','reason':'Waiting for the next completed one-minute candle'}
        risk['last_bar']=last.time
        if position and not risk.get('entry_time'):
            risk['entry_time']=now.isoformat()
        if not position:
            risk['entry_time']=''
        held=sum(timestamp(b.time)>=timestamp(risk['entry_time']) for b in bars) if risk.get('entry_time') else 0
        action,reason=signal(bars,self.config['strategy'],bool(qty),held)
        if qty and (last.close<=number(position['cost_price'])*(1-self.limits.stop_loss) or risk['halted'] or daily_block):
            action,reason='sell','Stop or account risk threshold reached'
        self.store.set(self.key,risk)
        if action=='buy':
            if daily_block or risk['halted']:
                return {'action':'hold','reason':'Entry blocked by account risk threshold'}
            # A model is an optional entry veto. It can never block an exit.
            if self.config['model_review']:
                try:
                    review=LocalModel().review(bars,self.config['strategy'])
                    self.store.log('model_review',review)
                    if not review['allow']:
                        return {'action':'hold','reason':'Entry vetoed by local model: '+review['reason']}
                except Exception:
                    return {'action':'hold','reason':'Local model failed; entry blocked'}
            # Recheck age and account state after potentially slow model inference.
            if (datetime.now(UTC)-timestamp(last.time)).total_seconds()>180:
                return {'action':'hold','reason':'Model response arrived after candle freshness limit'}
            equity,cash,latest_day_pnl=balances(response_json(self.trade.account_v2.get_account_balance(self.account)))
            capital=min(equity,self.limits.initial_cash)
            if latest_day_pnl<=-capital*self.limits.daily_loss or equity<=risk['peak']-capital*self.limits.drawdown:
                return {'action':'hold','reason':'Account risk threshold changed during analysis; entry blocked'}
            if response_json(self.trade.account_v2.get_account_position(self.account)) or flatten_orders(response_json(self.trade.order_v3.list_order_open(self.account))):
                return {'action':'hold','reason':'Account changed during analysis; entry blocked'}
            limit=round(last.close*1.001,2)
            budget=min(cash,min(equity,self.limits.initial_cash)*self.limits.allocation)
            qty=math.floor(budget/(limit*1.005))  # leave a fee/cash buffer
            if qty<1:
                return {'action':'hold','reason':'Insufficient settled cash or allocation for one share'}
            return self.submit('buy',qty,limit,last.time,reason)
        if action=='sell' and qty:
            # A limit exit can remain unfilled. No guaranteed loss cap is claimed.
            return self.submit('sell',qty,round(last.close*.999,2),last.time,reason)
        return {'action':'hold','reason':reason}
