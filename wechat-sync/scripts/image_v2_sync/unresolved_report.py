"""List messages the media plan could not link (skipped.jsonl minus no_gain) as two UTF-8-BOM CSVs for manual follow-up in WeChat.

usage: unresolved_report.py <validation/sync-*-media-*/skipped.jsonl> <output dir>
writes unresolved-media-messages.csv (one row per message) and unresolved-media-by-conversation.csv (per-conversation counts).
Read-only on the archive. Output may contain private names: keep it under /Volumes/Data/wechat-sync/validation/.
"""
import sys,sqlite3,json,csv,datetime,collections
from pathlib import Path
skipped,outdir=Path(sys.argv[1]),Path(sys.argv[2])
c=sqlite3.connect('file:/Volumes/Data/wechat-sync/data/all-current-messages.sqlite3?mode=ro',uri=True)
names={r[0]:r[1] for r in c.execute('select conversation,conversation_name from conversation_summary')}
for u,d,n,rm in c.execute('select username,display_name,nickname,remark from contacts'):
    names.setdefault(u,rm or d or n)
TYPE={3:'图片',34:'语音',43:'视频',49:'文件/链接'}
def why(reason,notes):
    t=[n.split(':',1)[1].strip() if ':' in n else n for n in notes]
    if reason.startswith('identity') or reason.startswith('locator') or reason=='ambiguous_media_identity':return '身份/定位异常',reason
    if not t:return '本机没有媒体文件（微信未下载）',''
    j=';'.join(t)
    if 'SILK' in j:return '语音结构需人工审查',j
    if 'not_in_local_voiceinfo' in j:return '本机语音库无此条',j
    if 'no_key' in j:return '无法解密',j
    if 'md5_differs' in j or 'size_differs' in j:return '本机文件与声明不符（可能未下载完整）',j
    if 'foreign_hardlink' in j:return '文件与其他消息共享（硬链接），无法单独证明',j
    if 'thumbnail_pixels_not_declared' in j and len(set(t))==1:return '只有缩略图且尺寸/长度与声明不符',j
    return '其他：本机文件无法证明',j
rows=[];per=collections.defaultdict(collections.Counter)
for l in open(skipped):
    d=json.loads(l)
    if d['reason']=='no_gain':continue
    r=c.execute('select conversation,server_id,create_time,message_type,sender from messages where source=? and generation=? and table_name=? and local_id=?',d['pk']).fetchone()
    if r is None:continue
    cat,detail=why(d['reason'],d.get('notes',[]))
    conv,sid,ts,mt,snd=r
    rows.append(dict(会话名称=names.get(conv) or conv,会话ID=conv,群聊='是' if conv.endswith('@chatroom') else '否',消息时间=datetime.datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S'),类型=TYPE.get(mt & 0xFFFFFFFF,str(mt)),问题=cat,细节=detail,server_id=str(sid),发送者=names.get(snd) or snd))
    per[(conv,names.get(conv) or conv)][cat]+=1
rows.sort(key=lambda x:(x['会话名称'],x['消息时间']))
with open(outdir/'unresolved-media-messages.csv','w',newline='',encoding='utf-8-sig') as f:
    w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
cats=sorted({k for v in per.values() for k in v})
summ=[]
for (conv,name),cnt in per.items():
    ts=[x['消息时间'] for x in rows if x['会话ID']==conv]
    summ.append(dict(会话名称=name,会话ID=conv,群聊='是' if conv.endswith('@chatroom') else '否',合计=sum(cnt.values()),最早=min(ts),最晚=max(ts),**{k:cnt.get(k,0) for k in cats}))
summ.sort(key=lambda x:-x['合计'])
with open(outdir/'unresolved-media-by-conversation.csv','w',newline='',encoding='utf-8-sig') as f:
    w=csv.DictWriter(f,fieldnames=list(summ[0]));w.writeheader();w.writerows(summ)
print(len(rows),'messages',len(summ),'conversations')
print(collections.Counter(x['问题'] for x in rows).most_common())
print(collections.Counter(x['类型'] for x in rows).most_common())
for s in summ[:10]:print(s['合计'],s['会话名称'])
