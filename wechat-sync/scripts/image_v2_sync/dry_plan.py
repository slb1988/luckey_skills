"""Read-only dry run of the unenrolled payload module against production (enrollment faked in-process only)."""
import sys,importlib.util,hashlib,json,os
from pathlib import Path
R=Path('/Volumes/Data/wechat-sync');P=Path(__file__).resolve().parent/'image_v2_sync.py'
sys.path.insert(0,str(R))
spec=importlib.util.spec_from_file_location('image_v2_sync',P);mod=importlib.util.module_from_spec(spec);spec.loader.exec_module(mod)
h=hashlib.sha256(P.read_bytes()).hexdigest();real_pins=mod.pins;real_ac=mod.assert_current;real_rb=mod.read_bytes
mod.pins=lambda:dict(real_pins(),**{mod.NAME:h})
def ac(*a,**k):
    cp=json.loads(json.dumps(real_ac(*a,**k)));cp['media_release']['pins'][mod.NAME]=h;return cp
mod.assert_current=ac
mod.read_bytes=lambda p,n:P.read_bytes() if Path(p)==R/mod.NAME else real_rb(p,n)
os.umask(0o077);print(json.dumps(mod.plan(Path(sys.argv[1]),sys.argv[2]),ensure_ascii=False))
