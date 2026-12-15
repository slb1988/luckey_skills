"""Build one private, portable view from explicitly scoped collection projections."""
from collections import Counter
import hashlib
import os
from pathlib import Path
import re
import tempfile

from published_export.bundle import copy_assets, deliver, inventory, verified_manifest, verify_resources
from published_export.common import directory, encode, regular, require, strict
from published_export.selection import check_space
from .package import project, MAX_BYTES
from .source import open_source, PACKAGES

HERE = Path(__file__).parent
NAMES = re.compile(r"index\.html|site\.(?:css|js)|entries\.js|resource-report\.jsonl")
STATIC = ("index.html", "site.css", "site.js")
PREFIX = b"window.collectionSnapshot="
VERSION = "collection-site-1"


def sticker_ref(value):
    """Hash the complete canonical identifier, never the abbreviated display label."""
    return hashlib.sha256(("wechat-sticker-v1:" + value).encode()).hexdigest()


def group_name(root, backup, scope, sig):
    if not scope.group:
        return ""
    if scope.group in ("favorites", "custom"):
        return "收藏表情" if scope.group == "favorites" else "自定义表情"
    with open_source(root, backup, scope) as (db, cols, actual):
        require(sig == actual, "表情备份已变化")
        p = cols[PACKAGES]
        rows = db.execute(f'SELECT {p["package_name"]} FROM {PACKAGES} WHERE {p["package_id"]}=? COLLATE BINARY '
                          f'AND {p["remove_time"]}=0 LIMIT 2', (scope.group.split(":", 1)[1],)).fetchall()
        require(len(rows) == 1, "专辑身份不唯一")
        return rows[0][0] or "未命名专辑"


def prepare(root, backup, selections):
    groups, files, seen, plans = [], {}, set(), []
    records, slots = Counter(), Counter()
    total_bytes = 0
    for scope, schema in selections:
        key = scope.kind, scope.group
        require(key not in seen, "分类重复")
        seen.add(key)
        summary, rows, assets = project(root, backup, scope, schema)
        plans.append(summary["plan_sha256"])
        title = group_name(root, backup, scope, schema)
        for sha, item in assets.items():
            require(files.setdefault(sha, item)[1:] == item[1:], "资源发生冲突")
        for row in rows:
            origin = row.pop("source_id")
            row.pop("markdown", None)
            if scope.kind == "stickers":
                row["fingerprint"] = origin[:12]
                row["sticker_ref"] = sticker_ref(origin)
            for slot in row.get("media", {}).get("slots", ()):
                slots[slot["status"]] += 1
        records[scope.kind] += len(rows)
        group = dict(kind=scope.kind, name=title, rows=rows, omitted=sum(summary["omitted"].values()))
        if scope.kind == "stickers" and scope.group.startswith("package:"):
            group["album_ref"] = sticker_ref(scope.group.split(":", 1)[1])
        total_bytes += len(encode(group).encode())
        require(total_bytes <= MAX_BYTES, "资料页超出容量，请缩小范围")
        groups.append(group)
    require(set(records) == {"favorites", "stickers", "moments"} and sum(records.values()), "资料页需显式指定三个分类")
    payload = encode(groups).replace("<", "\\u003c").replace(">", "\\u003e").encode()
    seal = hashlib.sha256(encode(plans).encode() + b"\n" + payload).hexdigest()
    asset_bytes = sum(item[2] for item in files.values())
    info = dict(records=records, groups=len(groups), slots=slots, warnings=sum(
        bool(r["warnings"]) for g in groups for r in g["rows"]), omitted=sum(g["omitted"] for g in groups),
        assets=len(files), asset_bytes=asset_bytes, plan_sha256=seal,
        estimated_peak_bytes=len(payload) * 2 + asset_bytes + 4096 * len(files) + 1024**2)
    return info, groups, files, payload


def verify(folder, device, expected):
    require(re.fullmatch("[0-9a-f]{64}", expected or ""), "需要独立的资料页清单摘要")
    manifest, files, pin = verified_manifest(folder, device, expected, NAMES)
    require(manifest["version"] == VERSION and {*STATIC, "entries.js"} <= files.keys(), "不完整的资料页")
    summary = manifest["summary"]
    with regular(folder / "entries.js", device, private=True) as f:
        raw = f.read()
    require(raw.startswith(PREFIX) and raw.endswith(b";\n"), "资料页内容格式异常")
    groups = strict(raw[len(PREFIX):-2])
    counts, slots = Counter(), Counter()
    with regular(folder / "resource-report.jsonl", device, private=True) as report:
        for i, group in enumerate(groups):
            counts[group["kind"]] += len(group["rows"])
            for n, row in enumerate(group["rows"], 1):
                require(row["id"] == "m%d" % n and "source_id" not in row, "条目序号异常")
                if "media" in row:
                    require(strict(report.readline()) == dict(group=i, id=row["id"], **row["media"]), "资源映射异常")
                    slots.update(s["status"] for s in row["media"]["slots"])
        require(not report.read(1), "资源清单未对齐")
    require(counts == summary["records"] and slots == summary["slots"] and len(groups) == summary["groups"],
            "资料页数量不一致")
    verify_resources(folder, device, files, summary)
    return dict(records=dict(counts), groups=len(groups), manifest_sha256=pin, assets=summary["assets"])


def build(root, backup, selections, expected):
    info, groups, files, payload = prepare(root, backup, selections)
    require(info["plan_sha256"] == expected, "选区、资源或备份已改变")
    check_space(root, info["estimated_peak_bytes"])
    device = root.stat().st_dev
    tmp = directory(root / "collector/work/tmp", device, private=True)
    with tempfile.TemporaryDirectory(dir=tmp, prefix="collection-site-") as name:
        folder = directory(tmp / name, device, private=True) / "bundle"
        folder.mkdir(mode=0o700)
        for filename in STATIC:
            (folder / filename).write_bytes((HERE / filename).read_bytes())
        (folder / "entries.js").write_bytes(PREFIX + payload + b";\n")
        with (folder / "resource-report.jsonl").open("x", encoding="utf-8") as report:
            for i, group in enumerate(groups):
                for row in group["rows"]:
                    if "media" in row:
                        report.write(encode(dict(group=i, id=row["id"], **row["media"])) + "\n")
        copy_assets(backup, folder, files)
        manifest = dict(version=VERSION, summary=info, files=inventory(folder, device, NAMES))
        return deliver(root, folder, manifest, verify)
