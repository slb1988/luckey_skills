"""Select only existing verified edges. Never probe a native WeChat directory."""
import hashlib
import json
import re
from pathlib import Path

from .archive import COLS, PK, SEMANTICS
from .common import encode, require, strict

HASH = re.compile("[0-9a-f]{64}")
IMAGES = {"jpeg": "jpg", "png": "png", "gif": "gif", "webp": "webp"}
EXT = {**IMAGES, "iso_bmff": "mp4", "wav": "wav", "silk": "silk",
       "pdf": "pdf", "zip_container": "zip", "attachment": "bin"}
WHERE = " AND ".join(k + "=?" for k in PK)
VOICE_KEY = " AND ".join("CAST(json_extract(message_key,'$[%d]') AS TEXT)=?" % i for i in range(4))


def category(item):
    if item["type"] == 49 and item["subtype"] == "6":
        return "file"
    if item["type"] == 49 and item["subtype"] == "8":
        return "image"
    return {3: "image", 47: "image", 11000: "image", 34: "voice", 43: "video",
            62: "video", 11002: "file"}.get(item["type"])


def voice_proof(obj):
    return hashlib.sha256(json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def approved_revision(snapshot, old, current, link):
    fields = [k for k in COLS if k not in ("raw_json", "fingerprint", "updated_at")]
    if encode([old[k] for k in fields]) != encode([current[k] for k in fields]):
        return False
    a, b = (strict(row["raw_json"]) for row in (old, current))
    x, y = a.pop("download_status", None), b.pop("download_status", None)
    if type(x) is not int or type(y) is not int or x == y or encode(a) != encode(b):
        return False
    before, after = (voice_proof({k: row[k] for k in COLS}) for row in (old, current))
    return (before, after, voice_proof(link)) in snapshot.voice_revisions


def voice_assets(snapshot, row, old, assets, revised):
    links = snapshot.db.execute(
        "SELECT link_json FROM legacy.voice_links WHERE CASE WHEN json_valid(message_key) THEN "
        "json_type(message_key)='array' AND json_array_length(message_key)=4 AND " + VOICE_KEY + " ELSE 0 END",
        tuple(str(row[k]) for k in PK)).fetchall()
    if not links:
        return []
    require(len(links) == 1, "语音身份不唯一")
    link = strict(links[0][0])
    if revised and not approved_revision(snapshot, old, row, link):
        return []
    evidence = link["evidence"]
    for ref in (link["message"], evidence["snapshot_identity"]):
        for k in SEMANTICS:
            if k not in ref and k in ("message_type", "content"):
                continue
            value = old[k]
            require(k in ref and ((type(ref[k]) is type(value) and ref[k] == value)
                                  or (type(value) is int and ref[k] == str(value))), "语音快照不匹配")
    wav, source = link["sha256"], link["source_sha256"]
    require(HASH.fullmatch(wav) and HASH.fullmatch(source)
            and evidence["method"] == "VoiceInfo_chat_name_id_svr_id_and_silk_sha256"
            and evidence["conversation"] == old["conversation"] and evidence["svr_id"] == str(old["server_id"])
            and evidence["source_sha256"] == source and evidence["wav_sha256"] == wav
            and re.fullmatch("[1-9][0-9]*", str(evidence["chat_name_id"])), "语音证据不匹配")
    selected = [a for a in assets if (a["role"], a["format"], a["sha256"], a["displayable"])
                == ("voice_exact", "wav", wav, 1)]
    require(len(selected) == 1, "缺少已验证 WAV 关联")
    return selected + [a for a in assets if (a["role"], a["format"], a["sha256"]) ==
                       ("voice_original", "silk", source)]


def exact_assets(snapshot, row, kind):
    key = tuple(row[k] for k in PK)
    old = snapshot.db.execute("SELECT * FROM legacy.messages WHERE " + WHERE, key).fetchall()
    if not old:
        return []
    require(len(old) == 1, "媒体身份不唯一")
    old = old[0]
    revised = any(type(row[k]) is not type(old[k]) or row[k] != old[k] for k in SEMANTICS)
    if revised and kind != "voice":
        return snapshot.approved_images(snapshot.db, row, snapshot.root) if row["message_type"] == 3 else []
    require(hashlib.sha256(old["raw_json"].encode()).hexdigest() == old["fingerprint"], "媒体消息指纹不匹配")
    assets = snapshot.db.execute(
        "SELECT a.*,m.role,m.preferred FROM legacy.message_media m LEFT JOIN legacy.media_assets a USING(sha256) "
        "WHERE " + WHERE + " ORDER BY m.preferred DESC,a.size DESC,a.sha256,m.role", key).fetchall()
    require(all(a["sha256"] for a in assets), "已登记媒体缺少资产")
    if kind == "voice":
        return voice_assets(snapshot, row, old, assets, revised)
    return assets


def select(kind, assets, originals):
    images = [a for a in assets if a["format"] in IMAGES and a["displayable"] == 1
              and (a["width"] or 0) > 0 and (a["height"] or 0) > 0]
    if kind == "image" and images:
        best = max(images, key=lambda a: (a["width"] * a["height"], a["role"] != "thumbnail",
                                          a["preferred"], a["size"]))
        return ("thumbnail_only" if best["role"] == "thumbnail" else "available"), [best]
    if kind == "video":
        versions = [a for a in assets if a["format"] == "iso_bmff" and a["role"] in
                    ("video_original", "video_compatible")]
        playable = [a for a in versions if a["displayable"] == 1]
        raw = [a for a in versions if a["role"] == "video_original"]
        if playable:
            return "available", playable[:1] + ([a for a in raw if a != playable[0]] if originals else [])
        if versions:
            return "not_playable", raw if originals else []
        if images:
            return "cover_only", images[:1]
    if kind == "file":
        files = [a for a in assets if a["role"] == "attachment_original" and a["format"] in
                 ("pdf", "zip_container", "attachment")]
        if files:
            require(len(files) == 1, "附件不唯一")
            return "available", files
    if kind == "voice" and assets:
        return "available", assets if originals else assets[:1]
    return ("unsupported" if assets else "unlinked"), []


def attach(snapshot, row, item, options, files):
    kind = category(item)
    if not kind:
        return
    item["media"] = dict(kind=kind, status="skipped", files=[])
    if not options.linked or kind in options.skip:
        return
    assets = exact_assets(snapshot, row, kind)
    status, choices = select(kind, assets, options.originals)
    item["media"]["status"] = status
    for asset in choices:
        sha, size, fmt = asset["sha256"], asset["size"], asset["format"]
        src = Path(asset["path"])
        require(HASH.fullmatch(sha) and type(size) is int and size > 0 and len(src.parts) == 2
                and src.parts[0] == "media" and src.name not in ("", ".", "..")
                and str(src) == asset["path"], "媒体路径或摘要无效")
        dest = "assets/" + sha + "." + EXT[fmt]
        require(files.setdefault(sha, (src, dest, size)) == (src, dest, size), "同摘要资产冲突")
        item["media"]["files"].append(dict(path=dest, size=size, sha256=sha, role=asset["role"],
                                          format=fmt, displayable=bool(asset["displayable"])))
