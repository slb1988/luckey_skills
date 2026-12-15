"""Rebuild a private risk register from the publisher's outbox, never another writer/queue.

The calling sync owns both production locks. Only outbox identities are inspected.
An old gap may leave the register only after a matching receipt AND file readback.
"""
import csv
import hashlib
import os
import re
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from candidate import METHOD, WHERE, hash_ok, read_bytes
from generation_versions import packed, sha
from production_fast_core import digest, encode, fsync_dir, path_ok, require, strict

TYPES = {3: '图片', 34: '语音', 43: '视频', 49: '附件', 62: '短视频'}
ISSUES = {
    'missing': '未见有效关联', 'thumbnail': '仅缩略图级', 'unplayable': '视频未关联可播放版',
    'video_original': '视频原件未确认', 'raw_video': '已可播，未匹配声明的原画大小',
    'voice_pair': '语音原件、播放版或映射不全', 'unsupported': '当前流程不支持',
    'identity': '消息身份或版本需核对', 'unverified': '待验证回执和归档文件',
    'absent': '待办消失，未证实补回',
}
NOTES = {
    'identity': '身份冲突或不唯一', 'locator': '定位或声明异常', 'voice': '本机语音索引未命中',
    'size': '文件大小不符', 'proof': '本轮未取得有效文件证明', 'no_gain': '未找到更优版本',
}
CHANGE = {'new': '新增缺口', 'changed': '状态变化', 'recovered': '已核验补回'}
COLUMNS = 'conversation,server_id,create_time,message_type,fingerprint,deleted,sender'
LINKS = """SELECT e.role,e.preferred,a.format,a.displayable,a.width,a.height,a.sha256,a.size,a.path
           FROM message_media e LEFT JOIN media_assets a USING(sha256) WHERE """ + WHERE


def note(item):
    reason = item['reason']
    if reason.startswith('identity:') or reason == 'ambiguous_media_identity':
        return 'identity'
    if reason.startswith('locator:'):
        return 'locator'
    if reason == 'no_gain':
        return 'no_gain'
    notes = item.get('notes', [])
    if 'voice:not_in_local_voiceinfo' in notes:
        return 'voice'
    return 'size' if any('size_differs' in n for n in notes) else 'proof'


def bound_notes(root, name, cp, token):
    require(re.fullmatch(r'sync-[a-z0-9_-]+-media-[a-z0-9_-]+', name), 'invalid media evidence name')
    folder = path_ok(root / 'validation' / name)
    raw = read_bytes(folder / 'plan.json', 1024 * 1024)
    plan = strict(raw.decode())
    require(plan['root'] == str(root) and plan['scope'] == 'pending'
            and type(plan['head']) is int and plan['head'] == cp['last']
            and type(plan['count']) is int and plan['count'] >= 0, 'wrong media watch plan')
    if plan['count']:
        require(hashlib.sha256(raw).hexdigest() == token.get('plan'), 'not the latest committed media plan')
    else:
        require(plan['checkpoint'] == digest(cp), 'empty media plan drift')
    return path_ok(folder / 'skipped.jsonl')


def skipped_reasons(path):
    # Notes explain a miss; neither their presence nor absence can close a gap.
    with path_ok(path).open() as stream:
        return {packed(item['pk']): note(item) for item in map(strict, stream)}


def classify(kind, links, voice_link=False, raw_size=0):
    if kind not in (3, 34, 43, 49):
        return 'unsupported'
    if not links:
        return 'missing'
    if any(not hash_ok(a[6]) or not a[7] for a in links):
        return 'unverified'
    if kind == 3:
        images = [a for a in links if a[3] and a[2] in ('jpeg', 'png', 'webp', 'gif')]
        if not images:
            return 'missing'
        largest = max(a[4] * a[5] for a in images)
        thumb = max((a[4] * a[5] for a in images if a[0] == 'thumbnail'), default=0)
        return 'thumbnail' if largest <= thumb else None
    if kind == 43:
        if not any(a[1] and a[3] and a[2] == 'iso_bmff' for a in links):
            return 'unplayable'
        originals = [a[7] for a in links if a[0] == 'video_original' and a[2] == 'iso_bmff']
        if not originals:
            return 'video_original'
        return 'raw_video' if raw_size and raw_size not in originals else None
    if kind == 34:
        if (voice_link and any(a[0] == 'voice_original' for a in links)
                and any(a[0] == 'voice_exact' and a[2] == 'wav' and a[3] for a in links)):
            return None
        return 'voice_pair'
    return None if any(a[0] == 'attachment_original' for a in links) else 'missing'


def voice_keys(m):
    # Older links may serialize the same key with spaces or a string local_id.
    columns = ','.join(f"CAST(json_extract(message_key,'$[{i}]') AS TEXT)" for i in range(4))
    rows = m.execute(f"""SELECT message_key,{columns} FROM voice_links WHERE CASE WHEN json_valid(message_key)
                        THEN json_type(message_key)='array' AND json_array_length(message_key)=4 ELSE 0 END""")
    keys = {}
    for key, *parts in rows:
        identity = tuple(parts)
        keys[identity] = key if identity not in keys else None
    return keys


def mapped_voice(m, keys, pk, message, links):
    key = keys.get(tuple(map(str, pk)))
    if key is None:
        return False
    try:
        link = strict(m.execute('SELECT link_json FROM voice_links WHERE message_key=?', (key,)).fetchone()[0])
        evidence = link['evidence']
        expected = dict(zip(('source', 'generation', 'table_name', 'local_id'), pk))
        expected.update(conversation=message[0], server_id=message[1], create_time=message[2],
                        fingerprint=message[4], sender=message[6])
        for identity in (link['message'], evidence['snapshot_identity']):
            if any(str(identity[k]) != str(value) for k, value in expected.items()):
                return False
        return (evidence['method'] == METHOD and evidence['conversation'] == message[0]
                and evidence['svr_id'] == str(message[1]) and re.fullmatch('[1-9][0-9]*', str(evidence['chat_name_id']))
                and any(a[0] == 'voice_exact' and a[2] == 'wav' and a[3]
                        and a[6] == link['sha256'] == evidence['wav_sha256'] for a in links)
                and any(a[0] == 'voice_original' and a[6] == link['source_sha256'] == evidence['source_sha256']
                        for a in links))
    except (KeyError, TypeError, ValueError):
        return False


def inspect_job(t, m, pk, kind, message, keys):
    if (not message or message[3] != kind or message[5] or not message[0]
            or type(message[1]) is not int or message[1] <= 0):
        return 'identity', []
    links = m.execute(LINKS, pk).fetchall()
    base = kind & 0xffffffff
    if links:
        archived = m.execute('SELECT ' + COLUMNS + ' FROM messages WHERE ' + WHERE, pk).fetchone()
        if archived != message:
            return 'identity', []
    voice = base == 34 and links and mapped_voice(m, keys, pk, message, links)
    raw_size = 0
    if base == 43 and links:
        from image_v2_sync import video_decl
        content = t.execute('SELECT content FROM messages WHERE ' + WHERE, pk).fetchone()[0]
        try:
            value = video_decl([None] * 9 + [content]).get('rawlength', '0')
            if not re.fullmatch('[0-9]{1,12}', value or '0'):
                return 'video_original', links
            raw_size = int(value or 0)
        except ValueError:
            return 'video_original', links
    return classify(base, links, voice, raw_size), links


def verified(t, m, root, job, pk, snapshot, links):
    # Includes recovery after an interrupted sync. Never infer success from a vanished skip.
    receipt = t.execute("SELECT receipt FROM production_outbox WHERE job=? AND state='mapping_committed'",
                        (job,)).fetchone()
    media = m.execute('SELECT token FROM candidate_media_receipts WHERE job=?', (job,)).fetchone()
    if not receipt or not receipt[0] or receipt != media or strict(receipt[0]).get('job') != job:
        return False
    row = t.execute('SELECT * FROM messages WHERE ' + WHERE, pk).fetchone()
    if not links or sha(row) != snapshot or row != m.execute('SELECT * FROM messages WHERE ' + WHERE, pk).fetchone():
        return False
    for *_, h, size, rel in links:
        path = root / rel
        if (path.parent != root / 'media' or not path.name.startswith(h + '.')
                or type(size) is not int or not 0 < size <= 512 * 1024**2):
            return False
        try:
            data = read_bytes(path, size)
        except (OSError, ValueError):
            return False
        if len(data) != size or hashlib.sha256(data).hexdigest() != h:
            return False
    return True


def reconcile(t, m, root, prior, reasons, now):
    """Prior is None on first use. A baseline is not a burst of new missing messages."""
    old = dict(prior or {})
    gaps, changes = {}, []
    keys = voice_keys(m)
    counts = Counter(jobs=0, waiting=0, linked_waiting=0)
    for job, identity, snapshot, kind, state, receipt in t.execute(
            'SELECT job,identity,snapshot_sha,kind,state,receipt IS NOT NULL FROM production_outbox'):
        pk = strict(identity)
        require(type(pk) is list and len(pk) == 4 and all(type(s) is str for s in pk[:3])
                and type(pk[3]) is int and type(kind) is int and hash_ok(snapshot) and packed(pk) == identity
                and sha([pk, snapshot, kind]) == job, 'invalid outbox identity')
        waiting = state == 'waiting_authorization' and not receipt
        require(waiting or (state == 'mapping_committed' and receipt), 'invalid media job state')
        counts['jobs'] += 1
        counts['waiting'] += int(waiting)
        message = t.execute('SELECT ' + COLUMNS + ' FROM messages WHERE ' + WHERE, pk).fetchone()
        issue, links = inspect_job(t, m, pk, kind, message, keys)
        prev = old.pop(job, None)
        base = kind & 0xffffffff
        peer, sid, ts = (message[0], str(message[1]), message[2]) if message else ('', '', 0)
        if prev and (peer, sid) != (prev['peer'], prev['sid']):
            peer, sid, ts, issue = prev['peer'], prev['sid'], prev['ts'], 'identity'
        reason = ''
        if waiting:
            reason = reasons.get(identity, '') if reasons is not None else prev['note'] if prev else ''
        if reason == 'identity':
            issue = 'identity'
        if not issue and prev:
            if verified(t, m, root, job, pk, snapshot, links):
                changes.append(('recovered', prev))
                continue
            issue = 'unverified'
        if not issue:
            counts['linked_waiting'] += int(waiting)
            continue
        # A playable video is skipped by the current publisher, even for a waiting job.
        retry = (waiting and (kind in (3, 34) or base in (43, 49))
                 and issue in ('missing', 'thumbnail', 'unplayable') and reason != 'locator'
                 and not (base == 43 and any(a[3] and a[2] == 'iso_bmff' for a in links)))
        entry = dict(peer=peer, sid=sid, ts=ts or 0, kind=base, issue=issue, retry=retry,
                     since=prev['since'] if prev else now, note=reason)
        gaps[job] = entry
        if prev and (prev['issue'], prev['retry']) != (issue, retry):
            changes.append(('changed', entry))
        elif prior is not None and not prev:
            changes.append(('new', entry))
    for job, prev in old.items():
        gaps[job] = dict(prev, issue='absent', retry=False)
        if prev['issue'] != 'absent':
            changes.append(('changed', gaps[job]))
    return gaps, changes, counts


def summarize(gaps, changes, counts, now):
    def by_kind(entries):
        return dict(Counter(TYPES.get(e['kind'], '其他') for e in entries))

    retry = sum(e['retry'] for e in gaps.values())
    recent = [e for e in gaps.values() if now-7*86400 <= e['ts'] <= now]
    return dict(**counts, unresolved=len(gaps), retry=retry, outside_retry=len(gaps)-retry,
                by_issue=dict(Counter(e['issue'] for e in gaps.values())), by_kind=by_kind(gaps.values()),
                recent_7d=by_kind(recent), recent_7d_issues=dict(Counter(e['issue'] for e in recent)),
                new_issues=dict(Counter(e['issue'] for action, e in changes if action == 'new')),
                **{key: by_kind(e for action, e in changes if action == key) for key in CHANGE},
                deletion='blocked' if gaps else 'not_certified')


def date(ts):
    return datetime.fromtimestamp(ts).strftime('%Y-%m-%d %H:%M:%S') if ts else ''


def write_csv(stream, rows, now):
    writer = csv.writer(stream)
    writer.writerow(['截至', '变化', '消息时间', '类型', '会话ID', '消息ID', '缺口（补回行为原缺口）',
                     '下次同步', '最近记录', '首次标记'])
    for action, e in sorted(rows, key=lambda x: -x[1]['ts']):
        # Text columns: avoid spreadsheet formulas and 64-bit server ID rounding.
        todo = '已核验' if action == 'recovered' else ('自动重试' if e['retry'] else '需另核对')
        writer.writerow([date(now), CHANGE.get(action, ''), date(e['ts']), TYPES.get(e['kind'], '其他'),
                         "'" + e['peer'], "'" + e['sid'], ISSUES[e['issue']], todo,
                         NOTES.get(e['note'], ''), date(e['since'])])


@contextmanager
def atomic(path):
    if os.path.lexists(path):
        require(path_ok(path).is_file() and not path.stat().st_mode & 0o077, 'unsafe watch output')
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix='.watch-')
    try:
        with os.fdopen(fd, 'w', encoding='utf-8-sig' if path.suffix == '.csv' else 'utf-8', newline='') as f:
            yield f
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, path)
        fsync_dir(path.parent)
    finally:
        Path(tmp).unlink(missing_ok=True)


def refresh(t, m, root, out, cp, skipped=None):
    folder = path_ok(root / 'collector/work') / 'media-watch'
    folder.mkdir(mode=0o700, exist_ok=True)
    require(path_ok(folder).is_dir() and not folder.stat().st_mode & 0o077, 'unsafe media watch folder')
    path = folder / 'state.json'
    lineage = cp['source']['token']['lineage']
    prior = None
    if os.path.lexists(path):
        data = strict(path_ok(path).read_text())
        require(type(data['format']) is int and data['format'] == 1 and data['lineage'] == lineage
                and type(data['high']) is int and data['high'] <= cp['last'] and type(data['gaps']) is dict
                and data['digest'] == digest(data['gaps']), 'media watch state mismatch')
        prior = data['gaps']
    now = int(time.time())
    reasons = skipped_reasons(skipped) if skipped is not None else None
    gaps, changes, counts = reconcile(t, m, root, prior, reasons, now)
    summary = dict(summarize(gaps, changes, counts, now), baseline=prior is None, checked_at=date(now),
                   pending_run=out.name.startswith('sync-') and skipped is not None,
                   notes_from=skipped.parent.name if skipped is not None else None,
                   high=cp['last'], evidence=str(out.relative_to(root)),
                   directory=str(folder.relative_to(root)))
    with atomic(folder / '待补明细.csv') as f:
        write_csv(f, (('', e) for e in gaps.values()), now)
    with atomic(folder / '本轮变化.csv') as f:
        write_csv(f, changes, now)
    if changes:
        with atomic(out / 'media-changes.csv') as f:
            write_csv(f, changes, now)
    with atomic(out / 'media-watch.json') as f:
        f.write(encode(summary) + '\n')
    with atomic(folder / '摘要.json') as f:
        f.write(encode(summary) + '\n')
    with atomic(folder / 'state.json') as f:
        f.write(encode(dict(format=1, lineage=lineage, high=cp['last'], summary=summary,
                            gaps=gaps, digest=digest(gaps))) + '\n')
    return summary
