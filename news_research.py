"""Bounded primary-source RSS retrieval. No model-controlled URLs or article execution."""
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from html import unescape
import re
import urllib.request
from urllib.parse import urlparse
import xml.etree.ElementTree as ET

FEED = 'https://www.federalreserve.gov/feeds/press_all.xml'
MAX_BYTES = 512000


def safe_url(url):
    p = urlparse(url)
    return p.scheme == 'https' and p.hostname == 'www.federalreserve.gov' and not p.username and not p.password and p.port in (None,443)


class SourceRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not safe_url(newurl):
            raise ValueError('News redirect outside approved source')
        return super().redirect_request(req,fp,code,msg,headers,newurl)


def parse_feed(raw, now=None):
    if len(raw)>MAX_BYTES or b'<!DOCTYPE' in raw.upper() or b'<!ENTITY' in raw.upper():
        raise ValueError('Oversized or unsupported news feed')
    now = now or datetime.now(timezone.utc)
    root = ET.fromstring(raw)
    items, seen = [], set()
    for item in root.findall('./channel/item')[:100]:
        title = unescape(re.sub('<[^>]*>','',item.findtext('title',''))).strip()[:240]
        url = item.findtext('link','').strip()
        try:
            published = parsedate_to_datetime(item.findtext('pubDate',''))
            if published.tzinfo is None:continue
            published = published.astimezone(timezone.utc)
        except (TypeError,ValueError,OverflowError):continue
        if not title or not safe_url(url) or url in seen:continue
        if published > now or published < now-timedelta(days=7):continue
        seen.add(url)
        items.append(dict(title=title,url=url,published_at=published.isoformat()))
    return sorted(items,key=lambda i:i['published_at'],reverse=True)[:6]


def fetch_news():
    now = datetime.now(timezone.utc)
    result = dict(source=FEED,fetched_at=now.isoformat(),status='unavailable',items=[],
                  coverage='Federal Reserve press-release headlines only; not comprehensive stock/crypto news. No full articles fetched.')
    try:
        opener = urllib.request.build_opener(SourceRedirects())
        req = urllib.request.Request(FEED,headers={'User-Agent':'CandlePilot-Research/1.0','Accept':'application/rss+xml, application/xml'})
        with opener.open(req,timeout=10) as response:
            raw = response.read(MAX_BYTES+1)
        result['items'] = parse_feed(raw,now)
        result['status'] = 'ok' if result['items'] else 'no_recent_items'
    except Exception:
        result['error'] = 'Source could not be verified or fetched; do not infer current news.'
    return result
