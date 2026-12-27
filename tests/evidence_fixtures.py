"""Offline fixture only: never market evidence."""
from datetime import datetime, timezone
from evidence import record


def bundle(symbol='SPY', now=None):
    now=now or datetime.now(timezone.utc)
    def row(kind,url):
        return record(symbol,kind,dict(title='OFFLINE FIXTURE',url=url,published_at=now.isoformat(),
                      excerpt='Offline source body for deterministic testing only.'),b'offline-fixture',now.isoformat(),'Fixture','Tests only')
    return dict(symbol=symbol,items=[row('news',f'https://finance.yahoo.com/news/{symbol}.html'),
           row('report','https://www.federalreserve.gov/newsevents/pressreleases/monetary.htm')])


class StaticEvidence:
    def get(self,symbol):return bundle(symbol)
    def refresh(self,symbol):return self.get(symbol)
