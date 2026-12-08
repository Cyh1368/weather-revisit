#!/usr/bin/env python3
"""Authenticated Kalshi PROD client for ~/weather-revisit/.env (RSA-PSS signing)."""
import base64,os,re,time,requests
from cryptography.hazmat.primitives import hashes,serialization
from cryptography.hazmat.primitives.asymmetric import padding
PROD="https://api.elections.kalshi.com"; PFX="/trade-api/v2"
def _env(path):
    raw=open(path).read(); env={}
    m=re.search(r"KALSHI_PRIVATE_KEY=(-----BEGIN [^\n]*PRIVATE KEY-----.*?-----END [^\n]*PRIVATE KEY-----)",raw,re.DOTALL)
    if m: env["KALSHI_PRIVATE_KEY"]=m.group(1).strip()
    for line in raw.splitlines():
        line=line.strip()
        if not line or line.startswith("#") or line.startswith("KALSHI_PRIVATE_KEY="): continue
        if "=" in line:
            k,v=line.split("=",1); env[k.strip()]=v.split("#")[0].strip()
    return env
class Kalshi:
    def __init__(self,envpath=None):
        env=_env(envpath or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),".env"))
        self.kid=env.get("KALSHI_API_KEY") or env.get("KALSHI_API_KEY_ID")
        self.priv=serialization.load_pem_private_key(env["KALSHI_PRIVATE_KEY"].encode(),password=None)
        self.s=requests.Session()
    def _sign(self,ts,method,path):
        msg=f"{ts}{method}{path}".encode()
        return base64.b64encode(self.priv.sign(msg,padding.PSS(mgf=padding.MGF1(hashes.SHA256()),
            salt_length=padding.PSS.DIGEST_LENGTH),hashes.SHA256())).decode()
    def _hdr(self,method,path):
        ts=str(int(time.time()*1000))
        return {"KALSHI-ACCESS-KEY":self.kid,"KALSHI-ACCESS-TIMESTAMP":ts,
                "KALSHI-ACCESS-SIGNATURE":self._sign(ts,method,path),"Content-Type":"application/json"}
    def req(self,method,route,params=None,json=None,timeout=30):
        path=PFX+route; r=self.s.request(method,PROD+path,params=params,json=json,headers=self._hdr(method,path),timeout=timeout)
        if r.status_code>=400: raise RuntimeError(f"{method} {route} -> {r.status_code}: {r.text}")
        return r.json() if r.text else {}
    def balance(self): return self.req("GET","/portfolio/balance")
if __name__=="__main__":
    k=Kalshi(); print("AUTH OK. balance:",k.balance())
