"""Offline archive audit. Run .venv/bin/python research/trading-audit/audit_existing.py.
Streams CSVs, makes no network calls and places no orders. Historical forecast
interval coverage is conservatively tested against the entire winning bin,
not a guessed exact settlement temperature. This is not current-model validation.
"""
import csv, json, sys, datetime, statistics
from pathlib import Path
from collections import defaultdict, Counter
ROOT=Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "scripts")]
from archive.backtests import backtest_lotto_live as b
def main():
    H=ROOT/'data/history'
    results=json.loads((ROOT/'data/market_results_cache.json').read_text())
    dates=sorted(p.stem.removeprefix('prices_') for p in H.glob('prices_*.csv'))
    metadata={}; inventory={}; selected={}; future=Counter(); age=[]
    for date in dates:
        fc={}; nfc=0; npr=0
        fpath=H/f'forecasts_{date}.csv'
        if fpath.exists():
            with fpath.open() as f:
                for r in csv.DictReader(f):
                    nfc+=1
                    if r['event_date']!=date: continue
                    fc[r['ts_utc'][:15],r['series']]=r
                    if not r['predicted_high_f']: continue
                    dt=datetime.datetime.fromisoformat(r['ts_utc'])
                    lm=b.local_min_of(r['icao'],r['ts_utc']) + dt.second/60 + dt.microsecond/60000000
                    for hour in (12,15,18):
                        # Latest observation at/before a fixed evaluation time, at most 10 minutes old.
                        if hour*60-10<=lm<=hour*60:
                            key=(date,r['series'],hour)
                            if key not in selected or r['ts_utc']>selected[key]['ts_utc']: selected[key]=r
        last={}
        with (H/f'prices_{date}.csv').open() as f:
            for r in csv.DictReader(f):
                npr+=1; metadata[r['ticker']]= {k:r[k] for k in ('series','event_date','cap_strike','floor_strike','subtitle')}
                if r['event_date']==date and r['status']=='active': last[r['ts_utc'][:15],r['ticker']]=r
        for (tick,tk),r in last.items():
            f=fc.get((tick,r['series']))
            if f:
                future['joined_market_rows']+=1
                delta=(datetime.datetime.fromisoformat(f['ts_utc'])-datetime.datetime.fromisoformat(r['ts_utc'])).total_seconds()
                if delta>0: future['forecast_after_quote']+=1; age.append(delta)
        inventory[date]={'forecast_rows':nfc,'price_rows':npr}
    winning=defaultdict(list)
    for tk,r in metadata.items():
        if results.get(tk)=='yes': winning[r['event_date'],r['series']].append((tk,r))
    coverage=defaultdict(lambda:Counter()); errors=[]
    for (date,series,hour),f in selected.items():
        ws=winning.get((date,series),[])
        if len(ws)!=1 or not f['high_ci95_f']: continue
        tk,r=ws[0]; lo=float(r['floor_strike'])-0.5 if r['floor_strike'] else float('-inf'); hi=float(r['cap_strike'])+0.5 if r['cap_strike'] else float('inf')
        # Expand winning integer bounds by 0.5F for rounding;
        # for tails use conservative bounds (never inflate miss count).
        pred=float(f['predicted_high_f']); hw=float(f['high_ci95_f'])
        miss=pred+hw<lo or pred-hw>hi
        c=coverage[hour]; c['n']+=1; c['definite_interval_misses']+=miss
        if f['peak_reached']=='1': c['peak_reached_n']+=1; c['peak_reached_definite_misses']+=miss
        if miss: errors.append({'date':date,'series':series,'hour':hour,'pred':pred,'half_width':hw,'winner':tk,'winner_subtitle':r['subtitle'],'peak_reached':f['peak_reached']})
    # Reproduce a single existing historical proxy, using cached outcomes only.
    pnls=b.run(dates,results,gate_mode='live',ens_margin=1.0)
    daily=defaultdict(float)
    for p,tk in pnls: daily[tk.split('-')[1]]+=p
    out={'method':'Offline audit of historical artifacts, not live MC calibration or executable P&L.', 'inventory':inventory,'market_result_cache_count':len(results),'metadata_markets':len(metadata),'missing_result_markets':sum(t not in results for t in metadata),'ten_minute_join':dict(future)|{'max_future_seconds':max(age,default=0),'median_future_seconds':statistics.median(age) if age else None},'historical_interval_coverage_conservative':dict(coverage),'definite_interval_misses':errors,'existing_lotto_proxy':{'positions':len(pnls),'wins':sum(p>0 for p,t in pnls),'pnl':sum(p for p,t in pnls),'minus_top2':sum(p for p,t in pnls)-sum(sorted((p for p,t in pnls),reverse=True)[:2]),'daily':dict(daily),'positions_detail':[{'ticker':t,'pnl':p} for p,t in pnls]},'june29_cached_results':{t:v for t,v in results.items() if t in ['KXHIGHTMIN-26JUN29-T94','KXHIGHTLV-26JUN29-B93.5','KXHIGHTSFO-26JUN29-B74.5','KXHIGHTPHX-26JUN29-B102.5']}}
    path = ROOT / "results" / "trading-audit" / "audit_results.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(out, indent=2) + "\n")
    print(json.dumps({k:v for k,v in out.items() if k not in ('inventory','definite_interval_misses','existing_lotto_proxy')},indent=2));print('proxy', {k:v for k,v in out['existing_lotto_proxy'].items() if k!='positions_detail'});print('Saved',path)


if __name__ == "__main__":
    main()
