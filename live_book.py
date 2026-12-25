"""Persistent, agent-owned $100 ledger and $40 trailing loss trigger.

Account balances and pre-existing holdings never determine the high-water mark.
All money and cumulative fill accounting use Decimal; network calls are external.
"""
from __future__ import annotations

import json
from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone

from safety import assert_order_allowed, assert_instrument_allowed

CAPITAL = Decimal('100')
TRAIL = Decimal('40')
MAX_ENTRY = Decimal('20')
TERMINAL = frozenset({'FILLED','CANCELED','CANCELLED','FAILED','REJECTED','EXPIRED'})


class LiveError(ValueError):
    """Controlled errors that contain no credentials or raw broker payloads."""


def dec(value):
    try:
        result = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise LiveError('Invalid numeric broker/ledger value') from None
    if not result.is_finite():
        raise LiveError('Non-finite broker/ledger value')
    return result


def validate_live_order(order):
    """Derive spend from the actual wire payload, never trust a caller's budget."""
    assert_order_allowed(order)
    allowed={'client_order_id','combo_type','symbol','instrument_type','market','side',
             'order_type','entrust_type','total_cash_amount','quantity','limit_price',
             'support_trading_session','time_in_force'}
    if set(order)-allowed or order.get('market')!='US' or order.get('time_in_force')!='DAY':
        raise LiveError('Unsupported live order fields/session')
    if order['instrument_type']=='EQUITY':
        if order.get('order_type')!='MARKET' or order.get('support_trading_session')!='CORE':
            raise LiveError('Live fractional ETF orders must be MARKET / CORE')
        if order['side']=='BUY':
            if order.get('entrust_type')!='AMOUNT' or 'quantity' in order:
                raise LiveError('ETF entries must use a capped cash amount')
            value=dec(order.get('total_cash_amount'))
            if value<5 or value>MAX_ENTRY:raise LiveError('ETF entry exceeds the $20 limit or is below minimum')
            return value
    else:
        if order.get('order_type')!='LIMIT' or order.get('entrust_type')!='QTY':
            raise LiveError('Live crypto orders must be quantity-based LIMIT orders')
        qty,price=dec(order.get('quantity')),dec(order.get('limit_price'))
        if qty<=0 or price<=0:raise LiveError('Invalid live crypto quantity/price')
        if order['side']=='BUY':
            value=qty*price
            if not 2<=value<=MAX_ENTRY:raise LiveError('Crypto entry exceeds $20 or is below minimum')
            return value
    if order['side']=='SELL':
        if order.get('entrust_type')!='QTY' or dec(order.get('quantity'))<=0 or 'total_cash_amount' in order:
            raise LiveError('Exits must specify positive owned quantity')
        return None
    raise LiveError('Unsupported live order')


class LiveBook:
    KEY = 'codex-live-v1'

    def __init__(self, store):
        self.store = store
        if store.get(self.KEY) is None:
            store.set(self.KEY, dict(capital='100',trail='40',cash='100',peak='100',equity='100',
                                     halted=False,exit_requested=False,fault='',accounts={},baseline={},
                                     positions={},orders={},seen={},entry_day='',entry_count=0))
        state=self.state()
        if dec(state['capital'])!=CAPITAL or dec(state['trail'])!=TRAIL:
            raise LiveError('Existing live ledger uses different capital/limits; do not erase it. Reconcile first.')

    def state(self):
        return self.store.get(self.KEY)

    def change(self, fn):
        # One atomic update covers reserve/fill/risk state, even across processes.
        with self.store.lock:
            db=self.store.db
            try:
                db.execute('BEGIN IMMEDIATE')
                s=json.loads(db.execute('SELECT value FROM kv WHERE key=?',(self.KEY,)).fetchone()[0])
                result=fn(s)
                db.execute('UPDATE kv SET value=? WHERE key=?',(json.dumps(s,allow_nan=False),self.KEY))
                db.commit()
                return result
            except Exception:
                db.rollback()
                raise

    def bind(self, accounts, baseline):
        def apply(s):
            if s['accounts'] and s['accounts']!=accounts:
                raise LiveError('Account binding changed. Do not reuse this ledger for another account.')
            if not s['accounts']:
                s['accounts'],s['baseline']=accounts,baseline
        self.change(apply)

    def request_exit(self):
        def apply(s):
            s['exit_requested']=True
            s['halted']=True
        self.change(apply)

    def fault(self, message):
        def apply(s):
            s['fault']=message
        self.change(apply)

    def observe(self, prices):
        def apply(s):
            equity=dec(s['cash'])
            for symbol,p in s['positions'].items():
                qty=dec(p['qty'])
                if qty:
                    assert_instrument_allowed(symbol,p['kind'])
                    if symbol not in prices:
                        raise LiveError('Cannot value an agent position; new orders blocked')
                    price=dec(prices[symbol])
                    if price<=0:raise LiveError('Invalid marking price')
                    equity+=qty*price
            peak=max(dec(s['peak']),equity)
            s['peak'],s['equity']=str(peak),str(equity)
            if equity<=peak-TRAIL or equity<0:
                s['halted']=True
                s['exit_requested']=True
            return dict(equity=str(equity),peak=str(peak),trigger=str(peak-TRAIL),halted=s['halted'])
        return self.change(apply)

    def seen(self, symbol, bar_time):
        def apply(s):
            if s['seen'].get(symbol)==bar_time:return True
            s['seen'][symbol]=bar_time
            return False
        return self.change(apply)

    def reserve(self, account, order, fee_reserve, max_notional):
        actual_notional=validate_live_order(order)
        fee,max_cost=dec(fee_reserve),dec(max_notional)
        if fee<0 or fee>1 or max_cost<=0:raise LiveError('Invalid order risk reservation')
        if order['side']=='BUY' and actual_notional!=max_cost:
            raise LiveError('Order spend and reserved notional do not match')
        now=datetime.now(timezone.utc)
        def apply(s):
            oid=order['client_order_id']
            if s['accounts'] and s['accounts'].get(order['instrument_type'])!=account:
                raise LiveError('Order is not bound to the approved account')
            if oid in s['orders']:return False
            if any(o['status'] not in TERMINAL for o in s['orders'].values()):
                raise LiveError('A pending or uncertain agent order must be reconciled first')
            symbol,side=order['symbol'],order['side']
            if side=='BUY':
                if s['halted'] or s['exit_requested'] or s['fault']:raise LiveError('Live entry is blocked')
                if any(dec(p['qty'])>0 for p in s['positions'].values()):raise LiveError('Only one agent position is permitted')
                if max_cost>MAX_ENTRY:raise LiveError('Entry exceeds the $20 notional cap')
                if max_cost+fee>dec(s['cash']):raise LiveError('Entry would exceed the agent-owned cash budget')
                if s['entry_day']!=now.date().isoformat():s['entry_day'],s['entry_count']=now.date().isoformat(),0
                if s['entry_count']>=4:raise LiveError('Daily entry limit reached; no new entries today')
                s['entry_count']+=1
            else:
                p=s['positions'].get(symbol)
                qty=dec(order.get('quantity',0))
                if not p or p['account']!=account or qty<=0 or qty>dec(p['qty']):
                    raise LiveError('Sell exceeds verified agent-owned quantity')
            s['orders'][oid]=dict(account=account,order=dict(order),status='RESERVED',
                                  qty='0',cost='0',fees='0',fee_reserve=str(fee),max_cost=str(max_cost),
                                  created=now.isoformat(),cancel_requested=False)
            return True
        return self.change(apply)

    def status(self, oid, status):
        self.change(lambda s:s['orders'][oid].update(status=status))

    def apply_detail(self, oid, item):
        def apply(s):
            record=s['orders'][oid]
            order=record['order']
            if item.get('client_order_id')!=oid or item.get('symbol')!=order['symbol'] or item.get('side')!=order['side']:
                raise LiveError('Broker order identity does not match the owned intent')
            qty=dec(item.get('filled_quantity') or 0)
            if qty<dec(record['qty']):raise LiveError('Broker cumulative fill quantity regressed')
            price=dec(item.get('filled_price') or 0)
            if qty>0 and price<=0:raise LiveError('Filled order has no usable execution price')
            cost=qty*price
            actual_fee=dec((item.get('commission') or {}).get('actual_commission') or 0)
            for fee in item.get('fees') or []:
                actual_fee+=dec(fee.get('actual_value') or fee.get('receivable_value') or 0)
            if actual_fee<0:raise LiveError('Invalid broker fee')
            # Keep a conservative fee provision if actual fees have not finalized.
            charged_fee=max(actual_fee,dec(record['fee_reserve'])) if qty>0 else Decimal(0)
            delta_qty=qty-dec(record['qty'])
            delta_cost=cost-dec(record['cost'])
            delta_fee=charged_fee-dec(record['fees'])
            symbol=order['symbol']
            position=s['positions'].setdefault(symbol,dict(account=record['account'],kind=order['instrument_type'],qty='0',cost='0',opened=record['created']))
            if order['side']=='BUY':
                position['qty']=str(dec(position['qty'])+delta_qty)
                position['cost']=str(dec(position['cost'])+delta_cost)
                s['cash']=str(dec(s['cash'])-delta_cost-delta_fee)
                if cost>dec(record['max_cost'])+Decimal('.02'):
                    s['fault']='Broker execution exceeded the reserved entry amount'
                    s['halted']=s['exit_requested']=True
            else:
                old_qty=dec(position['qty'])
                if delta_qty>old_qty:raise LiveError('Broker sell exceeds agent inventory')
                if old_qty>0:position['cost']=str(dec(position['cost'])*(old_qty-delta_qty)/old_qty)
                position['qty']=str(old_qty-delta_qty)
                s['cash']=str(dec(s['cash'])+delta_cost-delta_fee)
            record.update(qty=str(qty),cost=str(cost),fees=str(charged_fee),status=str(item.get('status','UNKNOWN')).upper(),
                          last_fee_check=datetime.now(timezone.utc).isoformat())
            if dec(s['cash'])<0:s['halted']=s['exit_requested']=True
        self.change(apply)

    def pending(self):
        return {oid:r for oid,r in self.state()['orders'].items() if r['status'] not in TERMINAL}

    def available(self):
        s=self.state()
        reserved=sum((dec(r['max_cost'])+dec(r['fee_reserve'])-dec(r['cost'])-dec(r['fees'])
                      for r in self.pending().values() if r['order']['side']=='BUY'),Decimal(0))
        return max(Decimal(0),dec(s['cash'])-max(Decimal(0),reserved))
