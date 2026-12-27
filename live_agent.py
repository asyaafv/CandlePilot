"""CandlePilot production runner. Default: read-only readiness check; --run trades."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
from decimal import Decimal, ROUND_DOWN, ROUND_UP
import json
import os
from pathlib import Path
import time
import uuid
from zoneinfo import ZoneInfo

from core import signal, timestamp
from live_book import LiveBook, LiveError, CAPITAL, TRAIL, MAX_ENTRY, TERMINAL, dec
from live_broker import WebullLive, UNIVERSE, create_live_clients
from model import LocalModel
from evidence import EvidenceCache, EvidenceError, usable_items, validate_citations
from preflight import ROOT
from safety import assert_order_allowed
from store import Store

UTC=timezone.utc
STOP_FILE=ROOT/'data'/'LIVE_STOP'


def load_model_settings():
    path=ROOT/'.env'
    names={'LM_STUDIO_URL','LM_STUDIO_MODEL','LM_STUDIO_TOKEN','SEC_USER_AGENT'}
    if path.exists():
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            if line.strip() and not line.lstrip().startswith('#') and '=' in line:
                name,value=line.split('=',1)
                if name.strip() in names:
                    os.environ.setdefault(name.strip(),value.strip().strip('"').strip("'"))


def equity_session(now=None, entry=False):
    dt=(now or datetime.now(UTC)).astimezone(ZoneInfo('America/New_York'))
    minute=dt.hour*60+dt.minute
    # Fresh quotes and CORE broker restrictions additionally reject holidays,
    # closures/halts. No claim of a complete exchange-calendar implementation.
    return dt.weekday()<5 and (575<=minute<945 if entry else 570<=minute<960)


def oid():
    return 'cl'+uuid.uuid4().hex[:30]


def entry_order(symbol, quote, budget):
    kind=UNIVERSE[symbol]
    amount=min(MAX_ENTRY,dec(budget)).quantize(Decimal('.01'),rounding=ROUND_DOWN)
    if amount<5:raise LiveError('Not enough agent cash for the minimum entry')
    order=dict(client_order_id=oid(),combo_type='NORMAL',symbol=symbol,
               instrument_type=kind,market='US',side='BUY')
    if kind=='EQUITY':
        if amount>=quote['ask']:raise LiveError('This runner uses fractional ETF entries only')
        order.update(order_type='MARKET',entrust_type='AMOUNT',total_cash_amount=str(amount),
                     support_trading_session='CORE',time_in_force='DAY')
        cost=amount
    else:
        limit=(quote['ask']*Decimal('1.001')).quantize(Decimal('.01'),rounding=ROUND_UP)
        qty=(amount/limit).quantize(Decimal('.00000001'),rounding=ROUND_DOWN)
        cost=qty*limit
        if cost<2:raise LiveError('Crypto entry is below the broker minimum')
        order.update(order_type='LIMIT',entrust_type='QTY',quantity=str(qty),limit_price=str(limit),time_in_force='DAY')
    assert_order_allowed(order)
    return order,cost


def exit_order(symbol, position, quote):
    qty=dec(position['qty'])
    if qty<=0:raise LiveError('No agent-owned quantity to exit')
    order=dict(client_order_id=oid(),combo_type='NORMAL',symbol=symbol,instrument_type=position['kind'],
               market='US',side='SELL',entrust_type='QTY',quantity=str(qty),time_in_force='DAY')
    if position['kind']=='EQUITY':
        order.update(order_type='MARKET',support_trading_session='CORE')
    else:
        limit=(quote['bid']*Decimal('.999')).quantize(Decimal('.01'),rounding=ROUND_DOWN)
        if limit<=0:raise LiveError('Invalid crypto exit limit')
        order.update(order_type='LIMIT',limit_price=str(limit))
    assert_order_allowed(order)
    return order


class LiveEngine:
    def __init__(self,broker,book,reviewer=None,stop_file=STOP_FILE,evidence=None):
        self.broker,self.book=broker,book
        # Model construction/configuration may fail. It must never prevent
        # restart monitoring or exits of an already-owned live position.
        self.reviewer=reviewer
        self.evidence=evidence if evidence is not None else EvidenceCache()
        self.entry_context=None
        self.stop_file=Path(stop_file)
        baseline={s:str(q) for s,q in broker.positions().items()}
        book.bind(broker.accounts,baseline)
        self.last='Connected; automatic trading is controlled by --run.'

    def log(self,kind,payload):
        self.book.store.log('live_'+kind,payload)

    def review_entry(self,bars,symbol):
        reviewer=self.reviewer if self.reviewer is not None else LocalModel()
        bundle=self.evidence.get(symbol)
        usable_items(bundle,symbol)
        quote=self.broker.quote(symbol)
        market=dict(candle_time=bars[-1].time,quote={k:str(v) for k,v in quote.items()},
                    source='Webull production API; completed M1 candles and current bid/ask')
        review=reviewer.review(bars,'trend',mode='live',symbol=symbol,instrument_type=UNIVERSE[symbol],
                               evidence=bundle,market_data=market)
        if not isinstance(review,dict) or type(review.get('allow')) is not bool or not isinstance(review.get('reason'),str):
            raise LiveError('Invalid model output; live entry blocked')
        validate_citations(review,bundle,symbol)
        self.entry_context=dict(symbol=symbol,evidence=bundle,review=review,market_data=market)
        self.log('review_evidence',self.entry_context)
        return review

    def inventory_ok(self):
        current=self.broker.positions()
        s=self.book.state()
        for symbol in UNIVERSE:
            expected=dec(s['baseline'].get(symbol,0))+dec(s['positions'].get(symbol,{}).get('qty',0))
            if abs(current.get(symbol,Decimal(0))-expected)>Decimal('.00000001'):
                self.last='Inventory mismatch or delayed broker position update. No new orders; reconcile external activity.'
                return False
        return True

    def reconcile(self):
        pending=self.book.pending()
        for order_id,record in pending.items():
            detail=self.broker.detail(record['account'],order_id)
            self.book.apply_detail(order_id,detail)
        # Fees can finalize after an order becomes terminal. Refresh one owned
        # historical order per cycle, at most once per five minutes per order.
        for order_id,record in self.book.state()['orders'].items():
            checked=record.get('last_fee_check',record['created'])
            if record['status'] in TERMINAL and (datetime.now(UTC)-timestamp(checked)).total_seconds()>300:
                try:
                    self.book.apply_detail(order_id,self.broker.detail(record['account'],order_id))
                except Exception:
                    self.log('fee_check_unavailable',{'order_id':order_id,'message':'Conservative fee provision retained.'})
                    self.book.change(lambda s:s['orders'][order_id].update(last_fee_check=datetime.now(UTC).isoformat()))
                break
        # Re-read state because cancellation never implies a fill/cancel outcome.
        for order_id,record in self.book.pending().items():
            age=(datetime.now(UTC)-timestamp(record['created'])).total_seconds()
            stop=self.book.state()['exit_requested']
            should_cancel=(stop and record['order']['side']=='BUY') or age>90
            if should_cancel and not record.get('cancel_requested'):
                # Only our persisted, approved order IDs can be canceled.
                self.broker.cancel_owned(record['account'],order_id,record['order'])
                self.book.change(lambda s:s['orders'][order_id].update(cancel_requested=True))
                self.log('cancel_requested',{'order_id':order_id})

    def submit(self,account,order,fee,max_cost):
        if self.stop_file.exists() and order['side']=='BUY':return False
        if order['side']=='BUY':
            context=self.entry_context
            if not context or context['symbol']!=order['symbol']:
                raise LiveError('Missing evidence-backed entry review')
            validate_citations(context['review'],context['evidence'],order['symbol'])
            if context['review'].get('allow') is not True:raise LiveError('Model veto blocks buy')
            if not 63<=(datetime.now(UTC)-timestamp(context['market_data']['candle_time'])).total_seconds()<=150:
                raise LiveError('Reviewed candle became stale; buy blocked')
            # Recheck latest cached snapshot: a refresh failure/withdrawal invalidates an earlier approval.
            current=usable_items(self.evidence.get(order['symbol']),order['symbol'])
            if any(i not in current for i in context['review']['evidence_ids']):
                raise LiveError('Evidence changed during review; buy blocked until fresh review')
        if not self.book.reserve(account,order,fee,max_cost):return False
        if order['side']=='BUY':
            self.log('decision_evidence',dict(client_order_id=order['client_order_id'],**context))
            self.entry_context=None
        order_id=order['client_order_id']
        # A persisted reservation is never resent after any ambiguous outcome.
        try:
            ack=self.broker.submit(account,order)
            if not isinstance(ack,dict) or ack.get('client_order_id')!=order_id or not ack.get('order_id'):
                raise LiveError('Unrecognized live order acknowledgement')
        except Exception:
            self.book.status(order_id,'UNKNOWN')
            self.log('unknown_order',{'order_id':order_id,'message':'Outcome unknown; new orders blocked until reconciliation.'})
            raise LiveError('Submission outcome unknown. Do not retry manually; runner will reconcile the saved ID.') from None
        self.book.status(order_id,'ACKNOWLEDGED')
        self.log('submitted',{'order_id':order_id,'symbol':order['symbol'],'side':order['side'],
                              'message':'Acknowledged only; fill not assumed'})
        return True

    def tick(self):
        self.book.change(lambda s:s.update(last_seen=datetime.now(UTC).isoformat()))
        if self.stop_file.exists():self.book.request_exit()
        self.reconcile()
        if self.book.pending():
            # Pending/partial orders also need trailing-risk monitoring. Never
            # submit an overlapping exit until the first order is confirmed.
            try:
                positions=self.book.state()['positions']
                marks={symbol:self.broker.quote(symbol)['bid'] for symbol,p in positions.items() if dec(p['qty'])>0}
                self.book.observe(marks)
            except Exception:
                pass  # The outstanding order remains reserved and entries stay blocked.
            self.last='Reconciling a pending/partial/uncertain owned order; no overlapping submission.'
            return
        if not self.inventory_ok():return
        state=self.book.state()
        held={s:p for s,p in state['positions'].items() if dec(p['qty'])>0}
        prices,quotes={},{}
        for symbol,p in held.items():
            try:
                quotes[symbol]=self.broker.quote(symbol)
                prices[symbol]=quotes[symbol]['bid']
            except Exception:
                self.last='Awaiting a fresh quote for an owned position. Monitoring continues; no new entries.'
                return
        risk=self.book.observe(prices)
        if held:
            for symbol,p in held.items():
                if p['kind']=='EQUITY' and not equity_session():
                    self.last='Owned ETF position remains; exit waits for regular market hours.'
                    continue
                state=self.book.state()
                reason=''
                if state['exit_requested']:reason='$40 trailing trigger or STOP_LIVE request'
                elif quotes[symbol]['bid']<=dec(p['cost'])/dec(p['qty'])*Decimal('.97'):
                    reason='3% local position stop threshold'
                elif p['kind']=='EQUITY' and not equity_session(entry=True):
                    reason='End-of-session ETF exit'
                else:
                    try:
                        bars=self.broker.bars(symbol)
                        action,_=signal(bars,'trend',True)
                        if action=='sell':reason='SMA(10) no longer above SMA(30)'
                    except Exception:
                        self.last='Entry/strategy data unavailable; quote-based stop monitoring continues.'
                if reason:
                    # No model approval, preview dependency, or fee ceiling blocks a risk exit.
                    order=exit_order(symbol,p,quotes[symbol])
                    self.submit(p['account'],order,Decimal('.25'),dec(p['qty'])*quotes[symbol]['ask'])
                    self.log('exit',{'symbol':symbol,'reason':reason})
                    self.last='Owned-position exit submitted; waiting for actual fill.'
                    return
            self.last='Monitoring the agent-owned position. No new entry while it exists.'
            return
        if self.book.state()['halted']:
            self.last='Agent halted and flat. Trailing halt persists; no automatic restart.'
            return
        # Any unrelated working order can consume shared cash. Never cancel it.
        if self.broker.working():
            self.last='Unrelated working order detected; no new entries. It will not be modified.'
            return
        candidates=[]
        errors=[]
        for symbol,kind in UNIVERSE.items():
            if kind not in self.broker.accounts:continue
            if kind=='EQUITY' and not equity_session(entry=True):continue
            if dec(state['baseline'].get(symbol,0))>0:continue  # never mix existing lots with agent lots
            try:
                if self.broker.cash(kind)<6:continue
                bars=self.broker.bars(symbol)
                if self.book.state()['seen'].get(symbol)==bars[-1].time:continue
                usable_items(self.evidence.get(symbol),symbol)
                action,_=signal(bars,'trend')
                if action=='buy':
                    closes=[b.close for b in bars[-30:]]
                    strength=(sum(closes[-10:])/10)/(sum(closes)/30)-1
                    candidates.append((strength,symbol,bars))
            except Exception:
                errors.append(symbol)
        if not candidates:
            self.last='No eligible signal / funding / fresh news and report evidence. '+('Data unavailable for '+', '.join(errors) if errors else '')
            return
        _,symbol,bars=max(candidates,key=lambda x:x[0])
        if self.book.seen(symbol,bars[-1].time):return
        review=self.review_entry(bars,symbol)
        if not isinstance(review,dict) or type(review.get('allow')) is not bool or not isinstance(review.get('reason'),str):
            raise LiveError('Invalid model output; live entry blocked')
        self.log('model_review',dict(symbol=symbol,**review))
        if not review['allow']:
            self.last='Local model vetoed the entry.'
            return
        # Recheck account and quote after model inference. All order sizes come from code.
        if self.stop_file.exists():return
        if not self.inventory_ok() or self.broker.working():return
        if UNIVERSE[symbol]=='EQUITY' and not equity_session(entry=True):return
        if (datetime.now(UTC)-timestamp(bars[-1].time)).total_seconds()>150:
            self.last='Model review took too long; entry skipped.'
            return
        quote=self.broker.quote(symbol)
        budget=min(MAX_ENTRY,self.book.available()-1,self.broker.cash(UNIVERSE[symbol])-1)
        order,cost=entry_order(symbol,quote,budget)
        account=self.broker.accounts[UNIVERSE[symbol]]
        fee=self.broker.preview(account,order)
        # A second snapshot ensures old quotes aren't used after a slow preview.
        refreshed=self.broker.quote(symbol)
        if abs(refreshed['ask']/quote['ask']-1)>Decimal('.002'):
            self.last='Price moved after preview; entry skipped.'
            return
        if self.broker.cash(UNIVERSE[symbol])<cost+fee or self.stop_file.exists():return
        if not self.inventory_ok() or self.broker.working():return
        self.entry_context['market_data']['submission_quote']={k:str(v) for k,v in refreshed.items()}
        self.submit(account,order,fee,cost)
        self.last='Live entry submitted; waiting for broker fill reconciliation.'

    def check(self,progress=None):
        progress=progress or (lambda message: None)
        report={'mode':'PRODUCTION READINESS CHECK — no trades','capital':str(CAPITAL),'trailing_loss':str(TRAIL),
                'bitcoin':'BLOCKED','risk':self.book.observe({}) if not any(dec(p['qty']) for p in self.book.state()['positions'].values()) else 'Existing owned position: run monitor to mark it',
                'instruments':{}}
        passed=0
        model_checked=False
        checked_cash={}
        report['model']='Not checked: no eligible instrument yet'
        for symbol,kind in UNIVERSE.items():
            if kind not in self.broker.accounts:continue
            if dec(self.book.state()['baseline'].get(symbol,0))>0:
                report['instruments'][symbol]='Excluded: pre-existing user holding in this symbol'
                continue
            stage='market session'
            try:
                if kind=='EQUITY' and not equity_session(entry=True):
                    report['instruments'][symbol]='Check again during regular market hours'
                    progress(symbol+': market closed; no balance/data/preview call needed')
                    continue
                stage='cash balance'
                progress(symbol+': checking reported cash balance')
                if kind not in checked_cash:
                    checked_cash[kind]=self.broker.cash(kind)
                available=checked_cash[kind]
                diagnostics=getattr(self.broker,'last_cash_diagnostics',{})
                if isinstance(diagnostics,dict) and isinstance(diagnostics.get(kind),dict):
                    report.setdefault('funding',{})[kind]=diagnostics[kind]
                if available<6:
                    report['instruments'][symbol]='API-verified cash/buying power is below the entry minimum; inspect funding diagnostics. Shared buying power may differ from standalone crypto cash.'
                    continue
                stage='news and primary report'
                progress(symbol+': fetching news and primary report')
                self.evidence.refresh(symbol)
                bundle=self.evidence.get(symbol)
                usable_items(bundle,symbol)
                report.setdefault('evidence',{})[symbol]=bundle
                stage='current quote'
                progress(symbol+': checking current quote')
                quote=self.broker.quote(symbol)
                stage='completed candles'
                progress(symbol+': checking completed candles')
                bars=self.broker.bars(symbol)
                stage='entry construction'
                order,cost=entry_order(symbol,quote,min(MAX_ENTRY,available-1,self.book.available()-1))
                stage='order preview'
                progress(symbol+': requesting order preview; no order submitted')
                fee=self.broker.preview(self.broker.accounts[kind],order)
                report['instruments'][symbol]=f'Data and order preview passed; proposed notional <= ${cost:.2f}, fee reserve ${fee:.2f}'
                passed+=1
                if not model_checked:
                    stage='local model'
                    progress(symbol+': waiting for LM Studio structured review')
                    review=self.review_entry(bars,symbol)
                    if type(review.get('allow')) is not bool:raise LiveError('Invalid model response')
                    model_checked=True
                    report['model']='Local structured-output review passed (not a trading approval)'
            except EvidenceError as exc:
                report['instruments'][symbol]=str(exc)
                report.setdefault('evidence',{})[symbol]=self.evidence.get(symbol)
            except LiveError as exc:
                report['instruments'][symbol]=stage+' failed: '+str(exc)+' No order submitted.'
                progress(symbol+': '+stage+' failed')
            except Exception as exc:
                known={'cash_balance','settled_cash','buying_power','account_currency_assets',
                       'estimated_transaction_fee','result','bid','ask','last_trade_time'}
                field=exc.args[0] if isinstance(exc,KeyError) and exc.args and isinstance(exc.args[0],str) else None
                detail='missing expected field '+field if field in known else 'unexpected or unavailable response'
                report['instruments'][symbol]=stage+' failed: '+detail+'. Raw response omitted. No order submitted.'
                progress(symbol+': '+stage+' failed')
        report['ready_for_entries']=passed>0 and model_checked and not self.book.state()['halted'] and not self.book.pending()
        return report


class SingleRunner:
    def __enter__(self):
        folder=ROOT/'data';folder.mkdir(exist_ok=True)
        self.file=(folder/'live.lock').open('a+b')
        self.file.seek(0);self.file.write(b'0');self.file.flush();self.file.seek(0)
        try:
            if os.name=='nt':
                import msvcrt
                msvcrt.locking(self.file.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(self.file,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError:
            self.file.close()
            raise LiveError('Another live runner is using this folder') from None
        return self

    def __exit__(self,*args):
        self.file.close()


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--run',action='store_true',help='Submit REAL trades within the fixed $100/$40 policy')
    parser.add_argument('--prompt',action='store_true',help='Enter missing live keys privately')
    parser.add_argument('--stop',action='store_true',help='Ask the running agent to cancel owned buys and exit owned positions')
    args=parser.parse_args(argv)
    load_model_settings()
    (ROOT/'data').mkdir(exist_ok=True)
    if args.stop:
        STOP_FILE.touch()
        print('Stop request saved. Keep the runner open for reconciliation/exits; inspect Webull if it is not running.')
        return 0
    print('LIVE policy: $100 agent capital; $40 trailing shutdown; max $20 entry; BTC NEVER. No transfers or derivatives.',flush=True)
    try:
        with SingleRunner():
            print('Connecting to Webull; approve any device/2FA request in the Webull app.',flush=True)
            trade,data=create_live_clients(args.prompt)
            print('SDK initialized; requesting account list and permitted holdings.',flush=True)
            book=LiveBook(Store(ROOT/'data'/'live.sqlite3'))
            engine=LiveEngine(WebullLive(trade,data),book)
            if not args.run:
                print(json.dumps(engine.check(progress=lambda message: print(message,flush=True)),indent=2));return 0
            engine.evidence.start([s for s,k in UNIVERSE.items() if k in engine.broker.accounts])
            print('Evidence reader started; new entries wait for fresh news and a primary report.',flush=True)
            print('REAL automatic order submission enabled. LM Studio must be running for entries.',flush=True)
            print('STOP_LIVE.bat requests exits. Closing this window ends monitoring; it does not close positions.',flush=True)
            while True:
                try:
                    engine.tick()
                    state=book.state()
                    print(f"Equity ${dec(state['equity']):.2f} | peak ${dec(state['peak']):.2f} | trigger ${dec(state['peak'])-TRAIL:.2f} | {engine.last}",flush=True)
                except Exception as e:
                    message=str(e) if isinstance(e,LiveError) else 'Broker/model data unavailable or invalid; new orders blocked this cycle. Raw errors omitted.'
                    engine.log('blocked',{'message':message})
                    print(message,flush=True)
                time.sleep(10)
    except KeyboardInterrupt:
        print('\nMonitoring ended. Working orders and positions remain; inspect Webull. Bitcoin is never managed.')
        return 0
    except Exception as e:
        print(str(e) if isinstance(e,LiveError) else 'Live connection failed. Check local keys, SDK, 2FA, and permissions. Details omitted.')
        return 1


if __name__=='__main__':
    raise SystemExit(main())
