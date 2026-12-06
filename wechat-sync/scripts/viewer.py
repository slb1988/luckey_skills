#!/usr/bin/env python3
"""Bounded offline archive builder, rescan importer and read-only viewer."""
import sys, os, argparse, json
from pathlib import Path
sys.dont_write_bytecode=True
sys.path.insert(0,str(Path(__file__).resolve().parent/'viewer'))
os.umask(0o077)

def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
    for name in ('bootstrap','incremental'):
        q=sub.add_parser(name);q.add_argument('--source',required=True,type=Path);q.add_argument('--output',required=True,type=Path)
        q.add_argument('--self-id',required=True);q.add_argument('--peers',required=True,help='JSON object of allowed conversation IDs to display names')
        if name=='incremental':
            q.add_argument('--account-root',type=Path);q.add_argument('--authorized-kvcomm',type=Path,help='Explicitly authorized kvcomm directory; V2 keys stay in memory')
    q=sub.add_parser('media');q.add_argument('--output',required=True,type=Path);q.add_argument('--manifest',required=True,type=Path)
    q=sub.add_parser('serve');q.add_argument('--output',required=True,type=Path);q.add_argument('--host',choices=['127.0.0.1','0.0.0.0'],default='127.0.0.1');q.add_argument('--port',type=int,default=8890)
    a=p.parse_args();root=a.output.resolve()
    import archive,incremental as inc
    if a.command in ('bootstrap','incremental'):
        peers=json.loads(a.peers)
        if not isinstance(peers,dict) or not peers or not all(isinstance(k,str) and k and isinstance(v,str) and v for k,v in peers.items()):raise ValueError('Nonempty peer mapping required')
        if a.command=='bootstrap': result=archive.bootstrap(root,a.source.resolve(),a.self_id,peers)
        else:
            archive.configure(root,a.self_id,peers)
            if a.source.exists():archive.validate(a.source)
            if a.authorized_kvcomm and not a.account_root:raise ValueError('kvcomm requires explicit account root')
            hook=None
            if a.account_root:
                hook=lambda db,r,p,s:inc.media_scan(db,r,p,s,live=a.account_root.resolve(),kv=a.authorized_kvcomm,trial=None)
            result=inc.sync(root,a.source.resolve(),hook)
        print(json.dumps(result))
    elif a.command=='media':
        archive.configure(root)
        from media import import_manifest
        print(json.dumps(import_manifest(root,a.manifest.resolve())))
    else:
        cfg=archive.configure(root)
        import server
        server.ROOT=root;server.PEERS=set(cfg['peers']);server.SELF_ID=cfg['self_id']
        http=server.ThreadingHTTPServer((a.host,a.port),server.Handler)
        print('Read-only viewer http://'+a.host+':'+str(http.server_port),flush=True)
        try:http.serve_forever()
        except KeyboardInterrupt:pass
        finally:http.server_close()
if __name__=='__main__':
    try:main()
    except Exception as e:
        print(json.dumps({'status':'failed','error_type':type(e).__name__,'hint':'Check schema, explicit scope, paths and offline dependencies; no secret payload logged'}),file=sys.stderr)
        sys.exit(1)
