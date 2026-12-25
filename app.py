"""CandlePilot local dashboard. Run: python app.py"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
from pathlib import Path
import secrets
import sqlite3
import threading
import time
import webbrowser
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from core import Bar, Limits, Simulation, STRATEGIES, compare, metrics, read_csv, sample_bars, signal
from model import LocalModel
from analysis_tools import analyze_candles
from evidence import Collector
from store import Store
from safety import assert_instrument_allowed

ROOT = Path(__file__).resolve().parent


def load_env():
    path = ROOT/'.env'
    if path.exists():
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            if line.strip() and not line.lstrip().startswith('#') and '=' in line:
                k,v=line.split('=',1)
                os.environ.setdefault(k.strip(),v.strip().strip('"').strip("'"))


class Agent:
    def __init__(self, directory=ROOT/'data'):
        directory.mkdir(exist_ok=True,parents=True)
        self.store=Store(directory/'agent.sqlite3')
        self.lock=threading.RLock()
        self.stop=threading.Event()
        self.stop.set()  # never resume broker automation implicitly on app launch
        self.shutdown=threading.Event()
        self.busy=False
        self.config=self.store.get('config',dict(mode='demo',strategy='trend',model_review=False,
                                                symbol='SPY',limits=asdict(Limits())))
        self.bars=[Bar(**b) for b in self.store.get('bars',[asdict(b) for b in sample_bars()])]
        self.source=self.store.get('source','Synthetic demo — not actual market prices')
        self.cursor=self.store.get('cursor',30)
        self.sim=Simulation(Limits(**self.config['limits']),self.store.get('simulation'))
        self.webull=None
        self.last={'action':'hold','reason':'Ready. Start a replay or configure Webull sandbox.'}
        self.lab=self.store.get('lab')
        self.research=self.store.get('research')
        self.store.log('startup',{'message':'Paper dashboard starts paused. The live runner is a separate process.'})

    def save_sim(self):
        self.store.set('simulation',self.sim.s)
        self.store.set('cursor',self.cursor)

    def live_summary(self):
        path=ROOT/'data'/'live.sqlite3'
        if not path.exists():return None
        try:
            with sqlite3.connect('file:'+path.as_posix()+'?mode=ro',uri=True,timeout=1) as db:
                row=db.execute('SELECT value FROM kv WHERE key=?',('codex-live-v1',)).fetchone()
                audit=db.execute("SELECT time,payload FROM events WHERE kind='live_review_evidence' ORDER BY id DESC LIMIT 1").fetchone()
            if not row:return None
            s=json.loads(row[0])
            return dict(latest_evidence_review={'reviewed_at':audit[0],**json.loads(audit[1])} if audit else None,
                        capital=s['capital'],trailing_loss=s['trail'],equity=s['equity'],peak=s['peak'],
                        trigger=str(float(s['peak'])-float(s['trail'])),halted=s['halted'],
                        last_monitor_check=s.get('last_seen','Not running / readiness check only'),
                        positions={symbol:p['qty'] for symbol,p in s['positions'].items() if float(p['qty'])>0},
                        note='Live runner is separate. Paper Start/Pause buttons do not control it. Use STOP_LIVE.bat.')
        except Exception:
            return dict(note='Live status is temporarily unavailable; check the live runner console.')

    def snapshot(self):
        with self.lock:
            return dict(running=not self.stop.is_set(),busy=self.busy,config=self.config,
                        source=self.source,cursor=self.cursor,total=len(self.bars),
                        metrics=metrics(self.sim),simulation=self.sim.s,
                        bars=[asdict(b) for b in self.bars[max(0,self.cursor-100):self.cursor]],
                        last=self.last,strategies=STRATEGIES,events=self.store.events(),
                        lab=self.lab,research=self.research,live=self.live_summary(),
                        webull=self.store.get('webull_snapshot'),
                        credentials_present=bool(os.getenv('WEBULL_APP_KEY') and os.getenv('WEBULL_APP_SECRET')))

    def paused(self):
        if not self.stop.is_set() or self.busy:
            raise ValueError('Pause the agent and wait for the current operation before changing settings')

    def configure(self, body):
        with self.lock:
            self.paused()
            mode=body.get('mode','demo')
            strategy=body.get('strategy','trend')
            if mode not in ('demo','webull') or strategy not in STRATEGIES:
                raise ValueError('Invalid mode or strategy')
            symbol=str(body.get('symbol','SPY')).upper()
            assert_instrument_allowed(symbol, 'EQUITY')
            if symbol not in ('SPY','QQQ','IWM'):
                raise ValueError('This version supports SPY, QQQ, and IWM only')
            limits=Limits(**body.get('limits',self.config['limits']))
            self.config=dict(mode=mode,strategy=strategy,symbol=symbol,
                             model_review=body.get('model_review') is True,limits=asdict(limits))
            self.store.set('config',self.config)
            self.sim=Simulation(limits)
            self.cursor=30
            self.save_sim()
            self.webull=None
            self.store.log('configuration',self.config)
            return {'message':'Saved. Replay balance reset. Webull risk history retained.'}

    def action(self, name, body):
        if name=='stop':
            self.stop.set()
            self.store.log('pause',{'message':'New submissions paused. Existing Webull orders/positions remain; manage them in Webull.'})
            return {'message':'Paused. Existing Webull orders and positions remain in Webull.'}
        if name=='start':
            with self.lock:
                if self.busy:
                    raise ValueError('An operation is still finishing')
                if self.config['mode']=='webull' and not (os.getenv('WEBULL_APP_KEY') and os.getenv('WEBULL_APP_SECRET') and os.getenv('WEBULL_ACCOUNT_ID')):
                    raise ValueError('Add your SANDBOX credentials and Account ID to .env, then restart. See README.')
                if self.config['mode']=='demo' and self.cursor>=len(self.bars):
                    raise ValueError('Replay finished. Reset it first.')
                self.stop.clear()
                self.store.log('start',{'mode':self.config['mode']})
                return {'message':'Agent started in '+self.config['mode']+' mode'}
        if name=='configure':
            return self.configure(body)
        with self.lock:
            self.paused()
            self.busy=True
        try:
            if name=='reset':
                self.sim=Simulation(Limits(**self.config['limits']))
                self.cursor=30
                self.save_sim()
                return {'message':'Replay reset. Webull state and audit history preserved.'}
            if name=='upload':
                self.bars=read_csv(body.get('csv',''))
                self.source='Imported CSV — '+str(body.get('name','candles.csv'))[:100]+' (provenance not verified)'
                self.store.set('bars',[asdict(b) for b in self.bars])
                self.store.set('source',self.source)
                self.sim=Simulation(Limits(**self.config['limits']))
                self.cursor=30
                self.lab=None
                self.store.set('lab',None)
                self.save_sim()
                return {'message':f'Imported {len(self.bars)} candles'}
            if name=='demo':
                self.bars=sample_bars()
                self.source='Synthetic demo — not actual market prices'
                self.store.set('bars',[asdict(b) for b in self.bars])
                self.store.set('source',self.source)
                self.sim=Simulation(Limits(**self.config['limits']))
                self.cursor=30
                self.lab=None
                self.store.set('lab',None)
                self.save_sim()
                return {'message':'Synthetic demo restored'}
            if name=='lab':
                self.lab=compare(self.bars,Limits(**self.config['limits']))
                self.lab['source']=self.source
                self.store.set('lab',self.lab)
                self.store.log('experiment',{'source':self.source,'split':self.lab['split'],
                                            'limits':self.config['limits'],
                                            'results':{k:{part:{a:b for a,b in r.items() if a not in ('curve','trades')}
                                                               for part,r in v.items()} for k,v in self.lab['results'].items()}})
                return {'message':'Comparison complete. These are exploratory results, not proof of an edge.'}
            if name=='models':
                return {'models':LocalModel().models()}
            if name=='research':
                excerpt=str(body.get('excerpt',''))[:6000]
                context={'strategies':STRATEGIES,'dataset':self.source,
                         'source_excerpt':excerpt,'source_url':str(body.get('url',''))[:500],
                         'candle_analysis':analyze_candles(self.bars[:self.cursor]) if self.cursor>=30 else None}
                if self.lab:
                    context['evaluation']={k:{a:b for a,b in v['evaluation'].items() if a not in ('curve','trades')} for k,v in self.lab['results'].items()}
                if body.get('fetch_news') is True:
                    context['evidence']=Collector().collect(self.config['symbol'])
                self.research=LocalModel().research(context)
                self.research['data_as_of']=context['candle_analysis']['as_of'] if context['candle_analysis'] else 'Warming up'
                self.research['candle_observations']=json.dumps(context['candle_analysis'],ensure_ascii=False)
                if 'evidence' in context:
                    self.research['news_and_report_sources']=json.dumps(context['evidence'],ensure_ascii=False)
                self.store.set('research',self.research)
                self.store.log('research',{'result':self.research,'supplied_url':context['source_url'],
                                           'note':'Fetched source evidence is current context, not input to historical backtests; proposals cannot change live rules.'})
                return {'message':'Local model analysis complete'}
            if name=='webull_check':
                from webull_bridge import WebullPaper
                self.webull=WebullPaper(self.store,self.config,self.stop)
                return self.webull.check()
            if name=='webull_bars':
                from webull_bridge import WebullPaper
                bridge=WebullPaper(self.store,self.config,self.stop)
                self.bars=bridge.bars(completed_only=True)
                self.source='Webull SANDBOX '+self.config['symbol']+' M1 — may be delayed/synthetic'
                self.store.set('bars',[asdict(b) for b in self.bars])
                self.store.set('source',self.source)
                self.sim=Simulation(Limits(**self.config['limits']))
                self.cursor=30
                self.save_sim()
                return {'message':f'Imported {len(self.bars)} Webull sandbox candles'}
            raise ValueError('Unknown action')
        finally:
            self.busy=False

    def replay_tick(self):
        if self.cursor>=len(self.bars):
            self.stop.set()
            return
        history=self.bars[max(0,self.cursor-100):self.cursor+1]
        review=True
        # Assess the previously proposed entry immediately before its next-open replay fill.
        if self.config['model_review'] and self.sim.s['pending'] and self.sim.s['pending']['side']=='buy':
            try:
                result=LocalModel().review(history[:-1],self.config['strategy'])
                review=result['allow']
                self.store.log('model_review',result)
            except Exception:
                review=False
                self.store.log('model_error',{'message':'Local model unavailable or output invalid; entry blocked'})
        if self.stop.is_set():
            return
        self.last=self.sim.step(history,self.config['strategy'],review)
        self.cursor+=1
        self.save_sim()
        if self.last['action']!='hold':
            self.store.log('decision',dict(self.last,time=history[-1].time))

    def worker(self):
        while not self.shutdown.wait(1):
            if self.stop.is_set():
                continue
            self.busy=True
            try:
                if self.config['mode']=='demo':
                    self.replay_tick()
                else:
                    from webull_bridge import WebullPaper
                    if self.webull is None:
                        self.webull=WebullPaper(self.store,self.config,self.stop)
                    self.last=self.webull.tick()
                    # Interruptible wait so dashboard remains responsive.
                    self.stop.wait(15)
            except Exception as e:
                self.stop.set()
                # Never persist SDK exceptions: they may contain request credentials.
                detail=str(e) if isinstance(e,ValueError) else 'Connection or broker error. Check setup; agent paused. Credentials omitted.'
                self.last={'action':'paused','reason':detail[:500]}
                self.store.log('error',self.last)
            finally:
                self.busy=False


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, value, status=200, content_type='application/json'):
        body=json.dumps(value,allow_nan=False).encode() if content_type=='application/json' else value
        self.send_response(status)
        self.send_header('Content-Type',content_type+'; charset=utf-8')
        self.send_header('Content-Length',str(len(body)))
        self.send_header('Cache-Control','no-store')
        self.send_header('X-Content-Type-Options','nosniff')
        self.send_header('Content-Security-Policy',"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(body)

    def allowed_host(self):
        port=self.server.server_port
        return self.headers.get('Host') in (f'127.0.0.1:{port}',f'localhost:{port}')

    def do_GET(self):
        if not self.allowed_host():
            return self.send({'error':'Invalid host'},403)
        if self.path=='/api/state':
            return self.send(self.server.agent.snapshot())
        if self.path=='/api/export':
            return self.send({'events':self.server.agent.store.events(), 'state':self.server.agent.snapshot()})
        files={'/':('index.html','text/html'),'/style.css':('style.css','text/css'),'/app.js':('app.js','application/javascript')}
        if self.path not in files:
            return self.send({'error':'Not found'},404)
        name,kind=files[self.path]
        content=(ROOT/'static'/name).read_bytes().replace(b'__CSRF__',self.server.csrf.encode())
        self.send(content,content_type=kind)

    def do_POST(self):
        expected=f'http://{self.headers.get("Host")}'
        if not self.allowed_host() or self.headers.get('Origin')!=expected or not secrets.compare_digest(self.headers.get('X-CSRF-Token',''),self.server.csrf):
            return self.send({'error':'Request rejected: open the local dashboard directly'},403)
        try:
            n=int(self.headers.get('Content-Length','0'))
            if not 0<n<=12000000:
                raise ValueError('Request must be 1 byte–12 MB')
            body=json.loads(self.rfile.read(n))
            if not isinstance(body,dict):
                raise ValueError('Expected a JSON object')
            result=self.server.agent.action(self.path.removeprefix('/api/'),body)
            self.send(result)
        except ValueError as e:
            self.send({'error':str(e)[:500]},400)
        except Exception:
            self.send({'error':'Operation failed. Check local model/broker setup. Secrets omitted.'},500)


def main():
    load_env()
    parser=argparse.ArgumentParser()
    parser.add_argument('--port',type=int,default=8765)
    parser.add_argument('--no-browser',action='store_true')
    args=parser.parse_args()
    agent=Agent()
    server=ThreadingHTTPServer(('127.0.0.1',args.port),Handler)
    server.agent,server.csrf=agent,secrets.token_urlsafe(32)
    threading.Thread(target=agent.worker,daemon=True).start()
    print(f'CandlePilot: http://127.0.0.1:{args.port}  |  PAPER ONLY  |  Ctrl+C to close',flush=True)
    if not args.no_browser:
        webbrowser.open(f'http://127.0.0.1:{args.port}')
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        agent.stop.set()
        agent.shutdown.set()
        server.server_close()


if __name__=='__main__':
    main()
