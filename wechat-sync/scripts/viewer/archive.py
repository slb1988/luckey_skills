"""Explicit collector-schema bootstrap; never opens encrypted source databases."""
import json, sqlite3, shutil, os
from pathlib import Path
import incremental as inc

def schema():
    return dict(messages='''CREATE TABLE messages(source TEXT,generation TEXT,table_name TEXT,local_id INTEGER,
      server_id INTEGER,conversation TEXT,sender TEXT,create_time INTEGER,message_type INTEGER,content TEXT,
      decode_status TEXT,raw_json TEXT NOT NULL,fingerprint TEXT NOT NULL,deleted INTEGER NOT NULL DEFAULT 0,
      first_seen REAL NOT NULL,updated_at REAL NOT NULL,PRIMARY KEY(source,generation,table_name,local_id))''',
      sources='CREATE TABLE sources(source TEXT PRIMARY KEY,generation TEXT NOT NULL)',
      contacts='CREATE TABLE contacts(username TEXT PRIMARY KEY,display_name TEXT,nickname TEXT,remark TEXT)',
      conversations='CREATE TABLE conversations(id TEXT PRIMARY KEY,display_name TEXT NOT NULL,account TEXT NOT NULL,message_count INTEGER,first_time INTEGER,last_time INTEGER)',
      media_assets='CREATE TABLE media_assets(sha256 TEXT PRIMARY KEY,path TEXT UNIQUE NOT NULL,format TEXT,size INTEGER,width INTEGER,height INTEGER,displayable INTEGER,validation_json TEXT)',
      message_media='''CREATE TABLE message_media(source TEXT,generation TEXT,table_name TEXT,local_id INTEGER,
      sha256 TEXT,role TEXT,evidence_json TEXT,preferred INTEGER DEFAULT 0,
      PRIMARY KEY(source,generation,table_name,local_id,sha256,role),
      FOREIGN KEY(source,generation,table_name,local_id) REFERENCES messages(source,generation,table_name,local_id),
      FOREIGN KEY(sha256) REFERENCES media_assets(sha256))''',
      export_runs='CREATE TABLE export_runs(id INTEGER PRIMARY KEY,created_at REAL,source_path TEXT,source_evidence_json TEXT,scope_json TEXT,validation_json TEXT)',
      voice_links='CREATE TABLE voice_links(identity TEXT PRIMARY KEY,link_json TEXT NOT NULL)',
      voice_archive='CREATE TABLE voice_archive(conversation TEXT,sha256 TEXT,duration_ms INTEGER,attribution TEXT)')

def validate(source):
    with inc.ro(source) as c:
        expected={'messages':inc.COLS,'sources':('source','generation'),'contacts':('username','display_name','nickname','remark')}
        for name,cols in expected.items():
            if tuple(r[1] for r in c.execute('PRAGMA table_info('+name+')'))!=cols:
                raise ValueError('Unsupported source schema: '+name)

def configure(root, self_id=None, peers=None):
    cfg=json.loads((root/'viewer-config.json').read_text())
    if self_id is not None and (self_id!=cfg['self_id'] or peers!=cfg['peers']):
        raise ValueError('Archive scope mismatch; use a new directory')
    inc.ACCOUNT=cfg['self_id'];inc.PEERS=cfg['peers']
    return cfg

def bootstrap(root,source,self_id,peers):
    validate(source)
    if root.exists(): raise ValueError('Output must be a new directory')
    root.mkdir(mode=0o700,parents=True)
    with inc.writer(root):
        with sqlite3.connect(root/'chat.sqlite') as c:
            for sql in schema().values():c.execute(sql)
            c.execute('CREATE VIEW current_messages AS SELECT * FROM messages')
            c.executemany('INSERT INTO conversations VALUES(?,?,?,0,NULL,NULL)',[(p,n,self_id) for p,n in peers.items()])
            c.execute('CREATE INDEX timeline ON messages(conversation,create_time,local_id)')
        (root/'viewer-config.json').write_text(json.dumps({'schema':1,'self_id':self_id,'peers':peers}))
        for p in (Path(__file__).resolve().parents[2]/'templates/viewer').iterdir():
            if p.is_file():shutil.copyfile(p,root/p.name)
    configure(root)
    return inc.sync(root,source,None)
