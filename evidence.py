"""Read-only source evidence. No model-chosen URLs, broker keys, orders, or code execution."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from hashlib import sha256
from html import unescape
from html.parser import HTMLParser
from pathlib import Path
import json
import os
import re
import threading
import time
import urllib.request
from urllib.parse import urlencode, urlparse
import xml.etree.ElementTree as ET

from core import timestamp
from safety import assert_instrument_allowed

UTC = timezone.utc
KINDS = {'SPY':'EQUITY','QQQ':'EQUITY','IWM':'EQUITY','ETHUSD':'CRYPTO','SOLUSD':'CRYPTO'}
YAHOO_SYMBOLS = {'SPY':'SPY','QQQ':'QQQ','IWM':'IWM','ETHUSD':'ETH-USD','SOLUSD':'SOL-USD'}
TERMS = {'SPY':r'\bSPY\b|S&P\s*500', 'QQQ':r'\bQQQ\b|Nasdaq[- ]?100',
         'IWM':r'\bIWM\b|Russell\s*2000|small[- ]cap',
         'ETHUSD':r'\bEthereum\b|\bEther\b|\bETH\b', 'SOLUSD':r'\bSolana\b|\bSOL\b'}
HOSTS = frozenset({'feeds.finance.yahoo.com','finance.yahoo.com','www.federalreserve.gov',
                   'www.sec.gov','data.sec.gov','blog.ethereum.org','status.solana.com'})
FED_FEED = 'https://www.federalreserve.gov/feeds/press_all.xml'
ETH_FEED = 'https://blog.ethereum.org/en/feed.xml'
SOL_REPORT = 'https://status.solana.com/api/v2/summary.json'
FETCH_AGE = 1200  # twenty minutes; refresh attempts every five minutes
MAX_BYTES = 2_000_000


class EvidenceError(ValueError):
    pass


def allowed_url(url):
    try:
        p = urlparse(url)
        return (p.scheme == 'https' and p.hostname in HOSTS and not p.username and not p.password
                and p.port in (None,443) and not p.fragment)
    except (ValueError,TypeError):return False


class SameHostRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not allowed_url(newurl) or urlparse(newurl).hostname != urlparse(req.full_url).hostname:
            raise EvidenceError('Cross-host or non-HTTPS evidence redirect blocked')
        return super().redirect_request(req,fp,code,msg,headers,newurl)


class Reader:
    def __init__(self):
        self.cache = {}
        self.last_sec = 0

    def get(self,url,ttl=240):
        if not allowed_url(url):raise EvidenceError('Unapproved source')
        now = time.monotonic()
        if url in self.cache and now-self.cache[url][0] < ttl:
            return self.cache[url][1:]
        headers = {'User-Agent':'CandlePilot-Evidence/1.0','Accept-Encoding':'identity'}
        if urlparse(url).hostname in ('www.sec.gov','data.sec.gov'):
            agent = os.getenv('SEC_USER_AGENT','').strip()
            if not re.fullmatch(r'[^\r\n]{3,150}\s+[^\s@]+@[^\s@]+\.[^\s@]+',agent) or 'example.com' in agent:
                raise EvidenceError('Set SEC_USER_AGENT locally to your name and contact email')
            headers['User-Agent'] = agent
            gap = .25-(now-self.last_sec)
            if gap>0:time.sleep(gap)
            self.last_sec = time.monotonic()
        opener = urllib.request.build_opener(SameHostRedirects())
        with opener.open(urllib.request.Request(url,headers=headers),timeout=8) as response:
            if response.status != 200:raise EvidenceError('Source did not return success')
            raw = response.read(MAX_BYTES+1)
        if len(raw)>MAX_BYTES:raise EvidenceError('Source exceeds size limit')
        # A cache hit preserves the original retrieval time; it is never re-dated.
        fetched = datetime.now(UTC).isoformat()
        if len(self.cache)>=128:
            self.cache.pop(min(self.cache,key=lambda k:self.cache[k][0]))
        self.cache[url] = (time.monotonic(),raw,fetched)
        return raw,fetched


def clean(value,limit=1000):
    return re.sub(r'\s+',' ',unescape(re.sub('<[^>]*>',' ',str(value)))).strip()[:limit]


def feed_time(value):
    try:return timestamp(value)
    except (ValueError,TypeError,OverflowError):
        parsed = parsedate_to_datetime(value)
        if parsed.tzinfo is None:raise EvidenceError('Undated timezone')
        return parsed.astimezone(UTC)


def feed_items(raw,now,days):
    if len(raw)>MAX_BYTES or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
        raise EvidenceError('Unsupported feed')
    root = ET.fromstring(raw)
    result,seen = [],set()
    entries = root.findall('.//item') or root.findall('{http://www.w3.org/2005/Atom}entry')
    for item in entries[:100]:
        def value(name):
            return item.findtext(name) or item.findtext('{http://www.w3.org/2005/Atom}'+name) or ''
        url = value('link')
        if not url:
            for link in item.findall('{http://www.w3.org/2005/Atom}link'):
                if link.get('rel','alternate')=='alternate':url=link.get('href','');break
        try:published = feed_time(value('pubDate') or value('published') or value('updated'))
        except (ValueError,TypeError,OverflowError,IndexError):continue
        if not allowed_url(url) or url in seen or not now-timedelta(days=days)<=published<=now:continue
        title = clean(value('title'),220)
        if not title:continue
        seen.add(url)
        result.append(dict(title=title,url=url,published_at=published.isoformat(),
                           excerpt=clean(value('description') or value('summary') or value('content'),500)))
    return sorted(result,key=lambda x:x['published_at'],reverse=True)


NAVIGATION_PHRASES = (
    'skip to main content', 'main menu toggle', 'search toggle button',
    'official websites use', 'back to home', 'federal reserve facebook page',
    'board members advisory councils', 'site map a-z index',
)


def navigation_only(text):
    lower = text.lower()
    return sum(phrase in lower for phrase in NAVIGATION_PHRASES) >= 2


def speculative_headline(title):
    return bool(re.search(r'price prediction|price forecast|could (?:push|surge|soar)|stocks to buy',
                          title,re.I))


class TextDocument(HTMLParser):
    """Prefer article bodies; discard site chrome, hidden elements and scripts."""
    VOID = frozenset(('area','base','br','col','embed','hr','img','input','link','meta','param','source','track','wbr'))
    IGNORE = frozenset(('script','style','noscript','nav','header','footer','aside','form','button','svg'))
    BODY_IDS = frozenset(('article','article-body','articlebody','article-content',
                          'articlecontent','release-body','press-release','pressrelease'))
    def __init__(self):
        super().__init__()
        self.stack=[];self.all=[];self.focus=[];self.article=[]
    def handle_starttag(self,tag,attrs):
        attrs=dict(attrs)
        parent=self.stack[-1] if self.stack else ('',False,False,False)
        hidden=(parent[1] or tag in self.IGNORE or 'hidden' in attrs
                or attrs.get('aria-hidden')=='true' or attrs.get('role') in ('navigation','banner','contentinfo'))
        identity=attrs.get('id','').lower()
        article=(parent[3] or tag=='article' or identity in self.BODY_IDS
                 or attrs.get('itemprop')=='articleBody')
        main=parent[2] or tag=='main' or attrs.get('role')=='main'
        if tag not in self.VOID:self.stack.append((tag,hidden,main,article))
    def handle_startendtag(self,tag,attrs):
        self.handle_starttag(tag,attrs)
        if tag not in self.VOID:self.handle_endtag(tag)
    def handle_endtag(self,tag):
        for i in range(len(self.stack)-1,-1,-1):
            if self.stack[i][0]==tag:
                del self.stack[i:]
                break
    def handle_data(self,data):
        _,hidden,main,article=self.stack[-1] if self.stack else ('',False,False,False)
        if hidden:return
        self.all.append(data)
        if main:self.focus.append(data)
        if article:self.article.append(data)


def excerpt(raw):
    parser=TextDocument();parser.feed(raw.decode('utf-8',errors='replace'))
    text=clean(' '.join(parser.article or parser.focus or parser.all),50000)
    # Legacy Fed pages use divs rather than semantic main/article elements.
    # The official release marker separates their navigation from the report.
    if navigation_only(text):
        marker=re.search(r'For release at\s+\d{1,2}:\d{2}\s*p\.?m\.?\s*(?:EST|EDT)',text,re.I)
        if marker:text=text[marker.end():].strip()
    if (len(text)<120 or navigation_only(text[:1400])
            or re.search(r'access denied|verify you are human|captcha|too many requests',text,re.I)):
        raise EvidenceError('No substantive report body extracted; website navigation is not evidence')
    return text[:1400]


def record(symbol,kind,item,raw,fetched,source,scope):
    digest=sha256(raw).hexdigest()
    result=dict(item,symbol=symbol,kind=kind,fetched_at=fetched,source=source,scope=scope,content_sha256=digest)
    result['id']=sha256((symbol+kind+item['url']+digest).encode()).hexdigest()[:24]
    return result


class Collector:
    def __init__(self,reader=None):self.reader=reader or Reader()

    def headline_news(self,symbol,now):
        url='https://feeds.finance.yahoo.com/rss/2.0/headline?'+urlencode(dict(s=YAHOO_SYMBOLS[symbol],region='US',lang='en-US'))
        raw,fetched=self.reader.get(url)
        rows=feed_items(raw,now,3)
        relevant=[r for r in rows if urlparse(r['url']).hostname=='finance.yahoo.com'
                  and re.search(TERMS[symbol],r['title']+' '+r['excerpt'],re.I)
                  and not speculative_headline(r['title'])]
        return [record(symbol,'news',r,raw,fetched,'Yahoo Finance RSS',
                       'Ticker-query headline and publisher summary; story body not independently verified.') for r in relevant[:3]]

    def macro_report(self,symbol,now):
        raw,_=self.reader.get(FED_FEED)
        rows=feed_items(raw,now,60)
        rows=[r for r in rows if urlparse(r['url']).hostname=='www.federalreserve.gov'
              and re.search(r'monetary|FOMC|economic|financial stability|industrial production',r['title'],re.I)]
        for row in rows[:2]:
            try:
                body,fetched=self.reader.get(row['url'])
                row['excerpt']=excerpt(body)
                return record(symbol,'report',row,body,fetched,'Federal Reserve',
                              'Primary-source macro context; not company earnings or a prediction for this asset.')
            except Exception:continue
        raise EvidenceError('No usable recent primary macro report')

    def ethereum_report(self,symbol,now):
        raw,_=self.reader.get(ETH_FEED)
        rows=[r for r in feed_items(raw,now,90) if re.search(
            r'upgrade|hard.?fork|mainnet|network|staking|validator|security|incident|outage|protocol',r['title'],re.I)]
        for row in rows[:2]:
            if urlparse(row['url']).hostname!='blog.ethereum.org':continue
            try:
                body,fetched=self.reader.get(row['url'])
                row['excerpt']=excerpt(body)
                return record(symbol,'report',row,body,fetched,'Ethereum Foundation blog',
                              'Official project update excerpt; not audited earnings or independent valuation.')
            except Exception:continue
        raise EvidenceError('No usable official Ethereum update')

    def solana_report(self,symbol,now):
        raw,fetched=self.reader.get(SOL_REPORT)
        data=json.loads(raw)
        if data.get('page',{}).get('url','').rstrip('/')!='https://status.solana.com':raise EvidenceError('Wrong status page')
        updated=timestamp(data['page']['updated_at'])
        if updated>now:raise EvidenceError('Future status update')
        status=data['status']
        if status.get('indicator') not in ('none','minor','major','critical'):raise EvidenceError('Unknown status')
        components=[dict(name=clean(c['name'],80),status=clean(c['status'],50)) for c in data['components'][:10]]
        row=dict(title='Solana operational status snapshot',url=SOL_REPORT,published_at=updated.isoformat(),
                 observed_at=fetched,excerpt=json.dumps(dict(status=status,components=components,
                    unresolved_incidents=len(data.get('incidents',[]))),ensure_ascii=False)[:1400])
        return record(symbol,'report',row,raw,fetched,'Solana Status',
                      'Current operational snapshot; last change date is not a new publication or financial report.')

    def sec_filings(self,symbol,now):
        # Optional issuer/fund filing metadata only. It never masquerades as a read report.
        if KINDS[symbol]!='EQUITY':return {'status':'not_applicable','note':'Spot crypto has no corporate 10-Q/10-K.'}
        try:
            raw,_=self.reader.get('https://www.sec.gov/files/company_tickers_exchange.json',ttl=86400)
            mapping=json.loads(raw);fields=mapping['fields']
            rows=[dict(zip(fields,row)) for row in mapping['data']]
            match=[r for r in rows if r.get('ticker')==symbol]
            if len(match)!=1:return {'status':'unavailable','note':'No unique SEC ticker mapping; no issuer report inferred.'}
            cik=int(match[0]['cik'])
            url=f'https://data.sec.gov/submissions/CIK{cik:010d}.json'
            raw,fetched=self.reader.get(url,ttl=3600)
            data=json.loads(raw)
            if int(data['cik'])!=cik:raise EvidenceError('CIK mismatch')
            recent=data['filings']['recent'];found=[]
            for i,form in enumerate(recent.get('form',[])[:300]):
                if form not in ('N-CSR','N-CSRS','N-30D','N-30B-2','485BPOS','497','10-K','10-Q'):continue
                when=timestamp(recent['filingDate'][i]+'T00:00:00Z')
                if not now-timedelta(days=400)<=when<=now:continue
                acc=recent['accessionNumber'][i];doc=recent['primaryDocument'][i]
                if not re.fullmatch(r'\d{10}-\d{2}-\d{6}',acc) or not re.fullmatch(r'[A-Za-z0-9_.-]+',doc):continue
                found.append(dict(form=form,filed_at=when.isoformat(),
                    url=f'https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace("-", "")}/{doc}'))
                if len(found)==2:break
            return dict(status='metadata_only' if found else 'no_recent_metadata',issuer=data.get('name',''),
                        fetched_at=fetched,source=url,filings=found,
                        note='Filing links only; documents not read. Fund issuer may cover multiple series. No earnings metrics inferred.')
        except Exception:
            return {'status':'unavailable','note':'SEC metadata unavailable; set SEC_USER_AGENT locally to name and email. Not used as report evidence.'}

    def collect(self,symbol):
        assert_instrument_allowed(symbol,KINDS.get(symbol))
        now=datetime.now(UTC);items=[];errors=[]
        try:
            news=self.headline_news(symbol,now)
            items.extend(news)
            if not news:errors.append('No relevant non-prediction headline with a valid publication date in the last 72 hours')
        except Exception:errors.append('Ticker news unavailable')
        try:
            method=self.ethereum_report if symbol=='ETHUSD' else self.solana_report if symbol=='SOLUSD' else self.macro_report
            items.append(method(symbol,now))
        except Exception:errors.append('Primary report unavailable')
        return dict(symbol=symbol,assembled_at=datetime.now(UTC).isoformat(),items=items,errors=errors,
                    sec_filings=self.sec_filings(symbol,now),
                    limits='Fetched evidence supports review; it does not prove headlines true, causality, completeness or profitability.')


def usable_items(bundle,symbol,now=None):
    assert_instrument_allowed(symbol,KINDS.get(symbol))
    now=now or datetime.now(UTC)
    if not isinstance(bundle,dict) or bundle.get('symbol')!=symbol:raise EvidenceError('Missing evidence for this symbol')
    valid={}
    for row in bundle.get('items',[]):
        try:
            if row['symbol']!=symbol or not allowed_url(row['url']):continue
            if not re.fullmatch(r'[a-f0-9]{24}',row['id']) or not re.fullmatch(r'[a-f0-9]{64}',row['content_sha256']):continue
            expected=sha256((symbol+row['kind']+row['url']+row['content_sha256']).encode()).hexdigest()[:24]
            if row['id']!=expected:continue
            if not row.get('title') or not row.get('excerpt'):continue
            if not 0<=(now-timestamp(row['fetched_at'])).total_seconds()<=FETCH_AGE:continue
            published=timestamp(row['published_at'])
            if published>now:continue
            host=urlparse(row['url']).hostname
            if row['kind']=='news':
                if host!='finance.yahoo.com' or now-published>timedelta(days=3) or speculative_headline(row['title']):continue
            elif row['kind']=='report':
                if navigation_only(row['excerpt']):continue
                if symbol in ('SPY','QQQ','IWM'):
                    if host!='www.federalreserve.gov' or now-published>timedelta(days=60):continue
                elif symbol=='ETHUSD':
                    if host!='blog.ethereum.org' or now-published>timedelta(days=90):continue
                else:
                    if row['url']!=SOL_REPORT or row.get('observed_at')!=row['fetched_at']:continue
            else:continue
            valid[row['id']]=row
        except (KeyError,TypeError,ValueError,OverflowError):continue
    if not {'news','report'} <= {r['kind'] for r in valid.values()}:
        raise EvidenceError('Fresh ticker news AND a primary-source report are required; new entry blocked')
    return valid


def validate_citations(review,bundle,symbol,now=None):
    valid=usable_items(bundle,symbol,now)
    ids=review.get('evidence_ids')
    if not isinstance(ids,list) or not 2<=len(ids)<=4 or any(not isinstance(i,str) or i not in valid for i in ids):
        raise EvidenceError('Review must cite supplied source IDs only')
    if not {'news','report'} <= {valid[i]['kind'] for i in ids}:
        raise EvidenceError('Review must cite both ticker news and a primary report')
    return ids


class EvidenceCache:
    """Network work stays in a separate daemon. Trading/exits only read snapshots."""
    def __init__(self,collector=None):
        self.collector=collector or Collector();self.lock=threading.Lock();self.bundles={}
        self.stop_event=threading.Event();self.worker=None
    def get(self,symbol):
        with self.lock:return deepcopy(self.bundles.get(symbol,{}))
    def refresh(self,symbol):
        try:bundle=self.collector.collect(symbol)
        except Exception:bundle=dict(symbol=symbol,items=[],errors=['Evidence fetch failed'])
        # Replace failures too: never silently retain stale successful news.
        with self.lock:self.bundles[symbol]=deepcopy(bundle)
        return bundle
    def start(self,symbols):
        if self.worker:return
        wanted=tuple(symbols)
        for symbol in wanted:assert_instrument_allowed(symbol,KINDS.get(symbol))
        def run():
            while not self.stop_event.is_set():
                for symbol in wanted:
                    if self.stop_event.is_set():return
                    self.refresh(symbol)
                self.stop_event.wait(300)
        self.worker=threading.Thread(target=run,name='evidence-reader',daemon=True);self.worker.start()
    def close(self):self.stop_event.set()


def main(argv=None):
    import argparse
    parser=argparse.ArgumentParser(description='Fetch and inspect real source evidence. No brokerage connection or orders.')
    parser.add_argument('--symbol',choices=tuple(KINDS),help='Default: inspect all approved instruments')
    args=parser.parse_args(argv)
    # Only the optional SEC identity is read, not brokerage credentials.
    path=Path(__file__).resolve().parent/'.env'
    if path.exists():
        for line in path.read_text(encoding='utf-8-sig').splitlines():
            if line.strip().startswith('SEC_USER_AGENT='):
                os.environ.setdefault('SEC_USER_AGENT',line.split('=',1)[1].strip().strip('"').strip("'"))
    collector=Collector();ready=0
    for symbol in ([args.symbol] if args.symbol else KINDS):
        bundle=collector.collect(symbol)
        try:
            usable_items(bundle,symbol);status='SOURCE EVIDENCE AVAILABLE (not a trade approval)';ready+=1
        except EvidenceError as exc:status=str(exc)
        print(json.dumps(dict(status=status,**bundle),indent=2,ensure_ascii=False),flush=True)
    return 0 if ready else 1


if __name__=='__main__':
    raise SystemExit(main())
