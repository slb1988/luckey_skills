"""Repeat sync_all.py until the collector reports caught up (bounded rounds). Any refusal stops the loop.

  "$PY" catch_up.py [--rounds 20] [--max-polls 40] [sync_all options, e.g. --media-scope none]
Prints one line per round from each round's validation/sync-*/result.json.
"""
import json,subprocess,sys,argparse
from pathlib import Path
HERE=Path(__file__).resolve().parent;ROOT=Path('/Volumes/Data/wechat-sync')
PY='/Users/sun/Library/Application Support/violoop/pc/runtime/python/venv/bin/python3'
ap=argparse.ArgumentParser();ap.add_argument('--rounds',type=int,default=20);ap.add_argument('--max-polls',type=int,default=40)
a,rest=ap.parse_known_args()
if '--media-scope' not in rest:rest+=['--media-scope','none']
for n in range(1,a.rounds+1):
    p=subprocess.run([PY,'-B',str(HERE/'sync_all.py'),'--max-polls',str(a.max_polls),*rest],capture_output=True,text=True)
    ev=next((l.split(' ',1)[1] for l in p.stdout.splitlines() if l.startswith('evidence ')),None)
    res=json.loads((Path(ev)/'result.json').read_text()) if ev and (Path(ev)/'result.json').exists() else None
    if p.returncode or res is None:
        print(json.dumps(dict(round=n,rc=p.returncode,evidence=ev,last=p.stdout.strip().splitlines()[-1:] if p.stdout else [])),flush=True);sys.exit(1)
    print(json.dumps(dict(round=n,state=res['state'],added=res['counts'].get('add',0),messages=res['after']['messages'],polls=res['polls'],evidence=res['evidence'])),flush=True)
    if res['caught_up']:sys.exit(0)
print(json.dumps(dict(state='rounds_exhausted_still_catching_up',rounds=a.rounds)),flush=True);sys.exit(3)
