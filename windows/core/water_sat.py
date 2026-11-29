"""Коса/лагуна по спутнику: русла рек из OSM + снимки Esri, без тяжёлого Overpass."""
from __future__ import annotations
import math, time
import numpy as np
from . import logbus, overpass, satscan
log = logbus.get("water.sat")
HIGHWAYS = "footway|cycleway|path|pedestrian|residential|service|unclassified|tertiary|secondary|primary|track"

def river_points(lat, lon, radius_m):
    q = (f'[out:json][timeout:60];way(around:{radius_m:.0f},{lat:.6f},{lon:.6f})'
         '["waterway"~"^(river|canal)$"];out geom;')
    try:
        els = overpass.fetch(q, overpass.FALLBACKS[0].replace("/api/interpreter","/api/interpreter") if False else "https://overpass-api.de/api/interpreter", attempts=2, timeout=70)
    except Exception as e:
        log.warning("русла не получены: %s", e); return []
    pts=[]
    for el in els or []:
        for p in el.get("geometry") or []: pts.append((p["lat"],p["lon"]))
    return pts

def _mask(img):
    a=np.asarray(img).astype(int); r,g,b=a[:,:,0],a[:,:,1],a[:,:,2]; br=(r+g+b)/3
    return (r-b<26)&(br>110)&(br<172)

def _parts(mask):
    from scipy import ndimage
    m=ndimage.binary_opening(mask,np.ones((3,3))); m=ndimage.binary_closing(m,np.ones((9,9)))
    lab,n=ndimage.label(m); H,W=m.shape; out=[]
    for k in range(1,n+1):
        ys,xs=np.where(lab==k); sz=len(xs)
        if sz<30000 or sz>110000: continue
        if xs.min()<4 or ys.min()<4 or xs.max()>W-5 or ys.max()>H-5: continue
        cx,cy=xs.mean(),ys.mean()
        cov=np.cov(np.vstack([xs-cx,ys-cy])); ev=np.linalg.eigvalsh(cov)
        if ev[1]<=0: continue
        el=float(np.sqrt(ev[1]/max(ev[0],1e-6)))
        if el<1.9: continue
        w,h=xs.max()-xs.min()+1, ys.max()-ys.min()+1
        if sz/float(w*h)<0.25: continue
        top=ys.min(); mx=xs[ys<=top+6].mean()
        out.append({"sz":sz,"elong":el,"cx":cx,"cy":cy,"north":(mx,top)})
    return out

def _px_ll(la0,lo0,z,size,px,py):
    mpp=satscan.mpp(z,la0)
    return (la0-(py-size/2)*mpp/110574.0, lo0+(px-size/2)*mpp/(111320.0*math.cos(math.radians(la0))))

def _nearest_path(lat,lon,max_m=300.0):
    q=(f'[out:json][timeout:25];way(around:{max_m:.0f},{lat:.6f},{lon:.6f})'
       f'["highway"~"^({HIGHWAYS})$"];out geom 50;')
    try: els=overpass.fetch(q,"https://overpass-api.de/api/interpreter",attempts=2,timeout=40)
    except Exception: return None
    best=None; kx=111320*max(math.cos(math.radians(lat)),0.05)
    for el in els or []:
        for p in el.get("geometry") or []:
            d=math.hypot((p["lat"]-lat)*110574,(p["lon"]-lon)*kx)
            if best is None or d<best[2]: best=(p["lat"],p["lon"],d)
    return best

def find(lat, lon, radius_km, top=5, progress=None, cancel=None):
    progress=progress or (lambda m,f=None: None)
    t0=time.time()
    pts=river_points(lat,lon,radius_km*1000+2500)
    if not pts: return []
    kx=111320*math.cos(math.radians(lat)); step=280.0; n=int(radius_km*1000/step)+1
    cells=[]
    for i in range(-n,n+1):
        for j in range(-n,n+1):
            la=lat+i*step/110574.0; lo=lon+j*step/kx
            if math.hypot((la-lat)*110574,(lo-lon)*kx)>radius_km*1000: continue
            if min(math.hypot((la-p[0])*110574,(lo-p[1])*kx) for p in pts[::max(1,len(pts)//300)])>1400: continue
            cells.append((la,lo))
    progress(f"Спутник: {len(cells)} клеток у рек…",0.05)
    found=[]
    for idx,(la,lo) in enumerate(cells):
        if cancel is not None and cancel.is_set(): raise satscan.Cancelled()
        img=satscan._stitch(la,lo,17,700).convert("RGB")
        for p in _parts(_mask(img)):
            nla,nlo=_px_ll(la,lo,17,700,p["north"][0],p["north"][1])
            found.append({"lat":nla,"lon":nlo,"lat0":la,"lon0":lo,"sz":p["sz"],"elong":round(p["elong"],1),"score":p["sz"]*p["elong"]})
        if idx%20==0: progress(f"Спутник: {idx} из {len(cells)}",0.05+0.6*idx/max(1,len(cells)))
    found.sort(key=lambda r:-r["score"])
    out=[]
    for r in found:
        if all(math.hypot((r["lat"]-o["lat"])*110574,(r["lon"]-o["lon"])*kx)>350 for o in out):
            out.append(r)
        if len(out)>=top: break
    progress("Спутник: привязка к дорожкам…",0.85)
    for r in out:
        s=_nearest_path(r["lat"],r["lon"])
        if s:
            r["shore_lat"],r["shore_lon"]=r["lat"],r["lon"]
            r["lat"],r["lon"]=s[0],s[1]; r["snap_m"]=round(s[2])
        r["secs"]=round(time.time()-t0)
    return out
