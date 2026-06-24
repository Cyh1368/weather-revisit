#!/usr/bin/env python3
"""Forward paper-logger for the Kalshi weather settlement-lag edge.
Every tick: read the EXACT settlement station obs (NWS), compute running daily extreme,
find buckets the realized obs has LOCKED, pull the live Kalshi orderbook, and log any
contract takeable at a profitable locked price (buy guaranteed-YES <100 / sell dead >0).
No orders are placed — this measures real fillable edge + fill persistence."""
import requests,re,datetime,json,time,math,os
from zoneinfo import ZoneInfo
B='https://api.elections.kalshi.com/trade-api/v2'
AW='https://aviationweather.gov/api/data/metar'   # real-time METAR, no key
LOG=os.path.join(os.path.dirname(__file__),'paper_log.jsonl')
# series -> (ICAO settlement station, tz, is_low)
CITY={"KXHIGHNY":("KNYC","America/New_York",False),"KXHIGHCHI":("KMDW","America/Chicago",False),
 "KXHIGHLAX":("KLAX","America/Los_Angeles",False),"KXHIGHDEN":("KDEN","America/Denver",False),
 "KXHIGHMIA":("KMIA","America/New_York",False),"KXHIGHAUS":("KAUS","America/Chicago",False),
 "KXHIGHPHIL":("KPHL","America/New_York",False),"KXHIGHTNOLA":("KMSY","America/Chicago",False),
 "KXLOWTBOS":("KBOS","America/New_York",True)}
S=requests.Session(); S.headers['User-Agent']='wx-paper-logger research'
def metar_day_extreme(icao,tz,low):
    """Running max/min (rounded F) of today's obs at the station, + latest ob time."""
    z=ZoneInfo(tz); now=datetime.datetime.now(z); day=now.date()
    try:
        r=S.get(AW,params={'ids':icao,'format':'json','hours':30,'taf':'false'},timeout=30)
        obs=r.json()
    except Exception as e: return None,None,0
    temps=[]
    for o in obs:
        t=o.get('temp'); ts=o.get('obsTime')
        if t is None or ts is None: continue
        dt=datetime.datetime.fromtimestamp(ts,tz=datetime.timezone.utc).astimezone(z)
        if dt.date()!=day: continue
        temps.append(round(t*9/5+32))
    if not temps: return None,None,0
    return (min(temps) if low else max(temps)), day, len(temps)
def bk(sub):
    s=sub.replace('°','').strip()
    for pat,f in [(r'(\d+)\s*or above',lambda m:('ge',int(m.group(1)),None)),
                  (r'(\d+)\s*or below',lambda m:('le',None,int(m.group(1)))),
                  (r'(\d+)\s*to\s*(\d+)',lambda m:('rng',int(m.group(1)),int(m.group(2))))]:
        m=re.match(pat,s)
        if m: return f(m)
def lock(kind,a,bb,ext,low):
    """Return (lock_type, margin) if realized extreme locks the bucket, else (None,None)."""
    if low:
        if kind=='le' and bb is not None and ext<=bb: return 'LOCKED_YES',bb-ext
        if kind in('rng','ge') and a is not None and ext<a: return 'DEAD_NO',a-ext
    else:
        if kind=='ge' and a is not None and ext>=a: return 'LOCKED_YES',ext-a
        if kind in('rng','le') and bb is not None and ext>bb: return 'DEAD_NO',ext-bb
    return None,None
def feec(p): return 0.07*p*(1-p)
def tick():
    stamp=datetime.datetime.now(datetime.timezone.utc).isoformat()
    found=[]
    for series,(icao,tz,low) in CITY.items():
        ext,day,nobs=metar_day_extreme(icao,tz,low)
        if ext is None: continue
        try:
            ms=S.get(B+'/markets',params={'series_ticker':series,'status':'open','limit':100},timeout=30).json().get('markets',[])
        except: continue
        dcode=day.strftime('%y%b%d').upper()
        for m in ms:
            if m['ticker'].split('-')[1]!=dcode: continue
            b=bk(m.get('yes_sub_title') or '')
            if not b: continue
            kind,a,bb=b
            lk,margin=lock(kind,a,bb,ext,low)
            if not lk or margin<1: continue          # require >=1F safety margin
            yb=round(float(m.get('yes_bid_dollars') or 0)*100)
            ya=round(float(m.get('yes_ask_dollars') or 1)*100)
            if lk=='DEAD_NO':
                resid=yb; px=(100-yb)/100; size=float(m.get('yes_bid_size_fp') or 0)
            else:
                resid=100-ya; px=ya/100; size=float(m.get('yes_ask_size_fp') or 0)
            if resid<=0: continue
            net=round(resid/100-feec(px),4)
            rec=dict(ts=stamp,ticker=m['ticker'],lock=lk,margin=margin,obs_ext=ext,nobs=nobs,
                     resid_c=resid,net_c=round(net*100,2),avail_size=size,sub=m.get('yes_sub_title'))
            found.append(rec)
    with open(LOG,'a') as f:
        for r in found: f.write(json.dumps(r)+'\n')
    return found

if __name__=='__main__':
    import sys
    once = '--once' in sys.argv
    while True:
        try:
            f=tick()
            print(datetime.datetime.now().strftime('%H:%M:%S'),f'logged {len(f)} locked-opportunity rows')
            for r in f[:10]: print('  ',r['ticker'],r['lock'],f"resid={r['resid_c']}c net={r['net_c']}c size={r['avail_size']} margin={r['margin']}F")
        except Exception as e:
            print('ERR',e)
        if once: break
        time.sleep(60)
