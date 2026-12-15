"""Collection projection and offline bundle; independent of message and media databases."""
from collections import Counter
from dataclasses import asdict
from html import escape
import hashlib
import re
import tempfile

from published_export.archive import viewer_contract
from published_export.bundle import copy_assets, deliver, inventory, verified_manifest, verify_resources
from published_export.common import directory, encode, regular, require, strict
from published_export.render import HERE, Pages, markdown, page, write_markdown
from published_export.selection import check_space
from .records import favorites, moments, stickers
from .resources import media_index, resolve
from .source import open_source

TITLES = {"favorites": "微信收藏", "stickers": "表情专辑", "moments": "我的朋友圈"}
NAMES = re.compile(r"index\.(?:html|json)|item-[1-9]\d*\.md|c1(?:\.html|-[1-9]\d*\.js)|reader\.(?:js|css)|resource-report\.jsonl")
MAX_BYTES = 32 * 1024**2
MAX_ITEMS = 10000


def collect(db, columns, scope, omitted):
    if scope.kind == "favorites":
        source = favorites(db, scope)
    elif scope.kind == "moments":
        source = moments(db, scope, omitted)
    else:
        source = stickers(db, columns, scope.group)
    keys, selected = set(), []
    size = 0
    for item in source:
        if scope.query.casefold() not in item.text.casefold():
            continue
        require(item.key not in keys, "选区内条目标识重复")
        keys.add(item.key)
        size += len(encode(asdict(item)).encode())
        require(len(keys) <= MAX_ITEMS and size <= MAX_BYTES, "选区过大，请按时间或 ID 分批")
        selected.append(item)
    if scope.ids and not scope.query and scope.since is None and scope.favorite_type is None:
        require(keys == set(scope.ids), "指定条目未全部通过身份与可见性检查")
    if scope.kind == "moments":
        selected.sort(key=lambda item: (item.time, int(item.key)))
    return selected


def project(root, backup, scope, expected_schema):
    scope.validate()
    require(viewer_contract(root)[0] == scope.owner, "只接受已绑定的本人备份")
    omitted = Counter()
    with open_source(root, backup, scope) as (db, columns, schema):
        require(expected_schema == schema, "结构或备份已变化，请重新检查")
        entries = collect(db, columns, scope, omitted)
    index = media_index(backup, scope, entries)
    files, rows = {}, []
    by_type, media = Counter(), Counter()
    seal = hashlib.sha256(encode([1, schema, asdict(scope)]).encode())
    length = 0
    for i, item in enumerate(entries, 1):
        links = resolve(backup, item, index, files, bool(scope.media_sha256), media)
        row = dict(id="m%d" % i, source_id=item.key, kind=item.label, time=item.time,
                   sender="我" if scope.kind == "moments" else "", text=item.text,
                   warnings=list(dict.fromkeys(item.warnings)))
        if scope.kind == "favorites":
            row["markdown"] = "item-%d.md" % i
        if links:
            row["media"] = links
        by_type["表情" if scope.kind == "stickers" else item.label] += 1
        raw = encode(row).encode()
        seal.update(raw)
        length += len(raw)
        require(length <= MAX_BYTES, "导出索引超过限额，请分批")
        rows.append(row)
    asset_bytes = sum(size for _, _, size in files.values())
    summary = dict(kind=scope.kind, plan_sha256=seal.hexdigest(), records=len(rows), by_type=by_type,
                   omitted=omitted, warnings=sum(bool(r["warnings"]) for r in rows), media=media,
                   assets=len(files), asset_bytes=asset_bytes,
                   estimated_peak_bytes=asset_bytes + 6 * length + 8192 * (len(rows) + len(files)) + 1024**2)
    return summary, rows, files


def render(folder, summary, rows):
    title = TITLES[summary["kind"]]
    pages = Pages(folder, "c1")
    links = ['<a class="chat" href="c1.html"><b>浏览和检索</b><span>%d 条 →</span></a>' % len(rows)]
    if summary["warnings"] or summary["omitted"]:
        links.append('<p class="notice">有提示的条目 %d · 未通过解析或身份检查 %d</p>' %
                     (summary["warnings"], sum(summary["omitted"].values())))
    with (folder / "resource-report.jsonl").open("x", encoding="utf-8") as report:
        for i, row in enumerate(rows):
            if i % 100 == 0:
                check_space(folder, 1024**2)
            if "markdown" in row:
                name = row["markdown"]
                heading = (row["text"].split("\n", 1)[0] or row["kind"])[:100]
                with (folder / name).open("x", encoding="utf-8") as md:
                    md.write("# " + markdown(heading) + "\n\n")
                    write_markdown(md, row)
                links.append('<a class="chat" href="%s"><b>%s</b><span>Markdown ↗</span></a>' %
                             (name, escape(heading)))
            if "media" in row:
                report.write(encode(dict(id=row["id"], **row["media"])) + "\n")
            pages.add(row)
    pages.finish(title, collection=summary["kind"])
    for name in ("reader.css", "reader.js"):
        (folder / name).write_bytes((HERE / name).read_bytes())
    (folder / "index.html").write_text(page(title, "".join(links)), encoding="utf-8")
    (folder / "index.json").write_text(encode(rows) + "\n", encoding="utf-8")


def verify(folder, device, expected):
    require(re.fullmatch("[0-9a-f]{64}", expected or ""), "请提供独立保存的清单摘要")
    manifest, files, actual = verified_manifest(folder, device, expected, NAMES)
    summary = manifest["summary"]
    require(manifest["version"] == "collections-1" and summary["kind"] in TITLES, "不支持的备份包")
    require({"index.json", "index.html", "reader.css", "reader.js", "c1.html", "c1-1.js"} <= files.keys(),
            "离线索引或阅读器缺失")
    with regular(folder / "index.json", device, private=True) as stream:
        rows = strict(stream.read())
    require(type(rows) is list and len(rows) == summary["records"] > 0, "索引条数不符")
    notes, ids = set(), set()
    with regular(folder / "resource-report.jsonl", device, private=True) as report:
        for number, row in enumerate(rows, 1):
            require(row["id"] == "m%d" % number and row["source_id"] not in ids, "条目重复或顺序异常")
            ids.add(row["source_id"])
            if summary["kind"] == "favorites":
                require(row["markdown"] == "item-%d.md" % number, "笔记编号不符")
                notes.add(row["markdown"])
            if "media" in row:
                require(strict(report.readline()) == dict(id=row["id"], **row["media"]), "资源清单与条目不符")
        require(not report.read(1), "出现多余资源记录")
    require(notes == {p for p in files if p.endswith(".md")}, "Markdown 与索引不一致")
    verify_resources(folder, device, files, summary)
    return dict(records=len(rows), assets=summary["assets"], manifest_sha256=actual, files=len(files))


def export(root, backup, scope, schema, expected):
    require(re.fullmatch("[0-9a-f]{64}", expected or ""), "请提供预检摘要")
    summary, rows, files = project(root, backup, scope, schema)
    require(expected == summary["plan_sha256"], "备份、范围或资源已变化，请重新预检")
    require(rows, "没有匹配条目，未导出")
    check_space(root, summary["estimated_peak_bytes"])
    device = root.stat().st_dev
    tmp = directory(root / "collector/work/tmp", device, private=True)
    with tempfile.TemporaryDirectory(dir=tmp, prefix="collection-") as name:
        folder = directory(tmp / name, device, private=True) / "bundle"
        folder.mkdir(mode=0o700)
        render(folder, summary, rows)
        copy_assets(backup, folder, files)
        manifest = dict(version="collections-1", summary=summary, files=inventory(folder, device, NAMES))
        return deliver(root, folder, manifest, verify)
