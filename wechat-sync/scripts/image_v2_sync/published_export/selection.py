"""Freeze just the requested projection, not the archive, under the publisher locks."""
import hashlib
import shutil
from collections import Counter
from contextlib import nullcontext
from dataclasses import asdict, dataclass
from datetime import datetime

from .archive import COLS, RESERVE
from .assets import attach
from .common import encode, require
from .content import descendants, project, search_text


@dataclass(frozen=True)
class Options:
    peers: tuple
    since: int = None
    until: int = None
    sender: str = None
    base: int = None
    subtype: int = None
    query: str = ""
    exclude_system: bool = False
    expand: bool = True
    linked: bool = False
    originals: bool = False
    skip: tuple = ()
    formats: tuple = ("md", "jsonl", "html")


@dataclass
class Selection:
    summary: dict
    titles: dict
    targets: dict
    files: dict
    spool_hashes: dict


def check_space(path, required):
    require(shutil.disk_usage(path).free >= RESERVE + required, "Data 空间不足，须保留 10 GiB")


def rows(db, peer, options):
    clauses, params = ["conversation=? COLLATE BINARY", "deleted=0"], [peer]
    for clause, value in (("create_time>=?", options.since), ("create_time<?", options.until),
                          ("sender=? COLLATE BINARY", options.sender), ("(message_type & 4294967295)=?", options.base)):
        if value is not None:
            clauses.append(clause)
            params.append(value)
    sql = ("SELECT " + ",".join(COLS) + ",sender_name FROM current_messages WHERE " +
           " AND ".join(clauses) + " ORDER BY create_time,source,generation,table_name,local_id")
    for row in db.execute(sql, params):
        require(row["conversation"] == peer, "选区身份不匹配")
        yield row


def selected(snapshot, peer, options, files):
    needle = options.query.casefold()
    for row in rows(snapshot.db, peer, options):
        snapshot.validate(tuple(row[k] for k in COLS))
        item = project(row, options.expand, options.exclude_system)
        if options.exclude_system and item["kind"] in ("系统消息", "拍一拍"):
            continue
        if options.subtype is not None and str(options.subtype) != item["subtype"]:
            continue
        if needle and needle not in search_text(item).casefold():
            continue
        sender = row["sender"]
        direction = ("self" if sender == snapshot.self_id else "peer" if sender and
                     (sender != peer if peer.endswith("@chatroom") else sender == peer) else "unknown")
        display = row["sender_name"]
        label = display if display and display != sender else "未识别成员" if peer.endswith("@chatroom") else "对方"
        item.update(time=datetime.fromtimestamp(row["create_time"]).astimezone().isoformat(timespec="seconds"),
                    direction=direction, sender="我" if direction == "self" else
                    "系统" if item["kind"] == "系统消息" else "发送者未识别" if direction == "unknown" else label)
        for child in descendants(item.get("children", ())):
            if "media_status" in child and (not options.linked or child["category"] in options.skip):
                child["media_status"] = "skipped"
        attach(snapshot, row, item, options, files)
        yield row, item


def scan(snapshot, options, spool=None):
    peers = options.peers
    require(peers and len(set(peers)) == len(peers), "会话范围为空或重复")
    require(options.since is None or options.until is None or options.since < options.until, "时间范围无效")
    require(options.formats and set(options.formats) <= {"html", "jsonl", "md"}, "导出格式无效")
    require(options.linked or not (options.skip or options.originals), "媒体选项需要 linked 模式")
    titles, targets, files, stats, spool_hashes = {}, {}, {}, {}, {}
    fingerprint = hashlib.sha256(encode([1, asdict(options), snapshot.checkpoint]).encode())
    for number, peer in enumerate(peers, 1):
        require(peer and not peer.isspace() and not snapshot.excluded(peer), "会话未获准或不在发布范围")
        entries = snapshot.db.execute("SELECT conversation_name FROM conversation_summary "
                                      "WHERE conversation=? COLLATE BINARY LIMIT 2", (peer,)).fetchall()
        require(len(entries) == 1, "会话未获准或不在发布范围")
        title = entries[0][0]
        titles["c%d" % number] = title if title and title != peer else "会话 %d" % number
    fingerprint.update(encode(titles).encode())
    total = data_size = 0
    for peer, key in zip(peers, titles):
        ids = {}
        if spool is not None:
            targets[key] = ids
        types, media = Counter(), Counter()
        count = nested = degraded = 0
        part = hashlib.sha256()
        handle = (spool / key).open("xb") if spool is not None else nullcontext()
        with handle as stream:
            for row, item in selected(snapshot, peer, options, files):
                count += 1
                total += 1
                item["id"] = "m%d" % count
                sid = row["server_id"]
                if stream is not None and type(sid) is int and sid > 0:
                    ids[str(sid)] = None if str(sid) in ids else item["id"]
                types[item["kind"]] += 1
                for child in descendants(item.get("children", ())):
                    nested += 1
                    if "media_status" in child:
                        media["nested:" + child["category"] + ":" + child["media_status"]] += 1
                degraded += bool(item["warnings"])
                if "media" in item:
                    media[item["media"]["kind"] + ":" + item["media"]["status"]] += 1
                data = (encode(item) + "\n").encode()
                fingerprint.update(encode([key, sid, row["fingerprint"]]).encode())
                fingerprint.update(data)
                data_size += len(data)
                if stream is not None:
                    if total % 100 == 1:
                        check_space(spool, len(data))
                    part.update(data)
                    stream.write(data)
        spool_hashes[key] = part.hexdigest()
        stats[key] = dict(messages=count, children=nested, with_warnings=degraded, types=types, media=media)
    asset_bytes = sum(size for _, _, size in files.values())
    fingerprint.update(encode({sha: (str(src), dst, size) for sha, (src, dst, size) in files.items()}).encode())
    # Private projection + requested views + per-file/report and long-forward markup.
    estimate = (data_size * (1 + sum({"jsonl": 1, "html": 3, "md": 2}[f] for f in options.formats))
                + asset_bytes + 4096 * (len(files) + 4 * len(peers)) + total * 512 + 1024**2)
    summary = dict(plan_sha256=fingerprint.hexdigest(), messages=total, conversations=stats,
                   formats=options.formats, forwards="expand" if options.expand else "summary",
                   media="linked" if options.linked else "none", originals=options.originals,
                   assets=len(files), asset_bytes=asset_bytes, estimated_peak_bytes=estimate)
    return Selection(summary, titles, targets, files, spool_hashes)
