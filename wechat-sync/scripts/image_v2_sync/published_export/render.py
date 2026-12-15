"""Portable writers. All filenames and fragment IDs are generated, never user text."""
from contextlib import ExitStack
import hashlib
from html import escape
from pathlib import Path
import re

from .common import encode, regular, require, strict
from .content import descendants
from .selection import check_space

HERE = Path(__file__).parent
MAX_ROWS = 500
MAX_BYTES = 4 * 1024**2
STATUS = {"unlinked": "未关联", "skipped": "按设置跳过", "thumbnail_only": "仅缩略图",
          "cover_only": "仅视频封面", "not_playable": "无可播放版本", "unsupported": "格式不支持",
          "available": "可用", "partial": "仅部分已关联", "download_only": "仅供下载", "text_only": "已提取正文"}


def markdown(value):
    # Escape raw markup, wiki embeds, block syntax and URI autolinks.
    return "<br>".join(re.sub(r"[^\w\u0080-\U0010ffff ]", lambda m: "&#%d;" % ord(m[0]), line)
                       for line in value.expandtabs().splitlines())


def child_lines(records, level=0):
    for child in records:
        text = " · ".join(filter(None, (child["time"], child["sender"], child["kind"], child["text"],
                                       STATUS.get(child.get("media_status")))))
        yield level, text
        yield from child_lines(child.get("children", ()), level + 1)


def write_markdown(stream, row):
    stream.write('<a id="%s"></a>\n\n' % row["id"])
    stream.write("### %s · %s · %s\n\n" % (row["time"], markdown(row["sender"]), markdown(row["kind"])))
    if "reply" in row:
        target = row["reply"]
        stream.write(("> [查看引用原消息](#%s)" % target if target else "> 引用不在选区或无法定位") + "\n\n")
    stream.write(markdown(row["text"]) + "\n\n")
    for level, text in child_lines(row.get("children", ())):
        stream.write("  " * level + "- " + markdown(text) + "\n")
    media = row.get("media")
    if media:
        stream.write("\n资源：" + STATUS[media["status"]] + "\n")
        for asset in media["files"]:
            embed = "!" if asset["displayable"] and asset["format"] in ("jpeg", "png", "gif", "webp") else ""
            stream.write("\n%s[%s](%s)\n" % (embed, markdown(asset["role"]), asset["path"]))
    for warning in row["warnings"]:
        stream.write("\n> 提示：" + markdown(warning) + "\n")
    stream.write("\n")


def page(title, body, script=False):
    return ("""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; media-src 'self'; base-uri 'none'; form-action 'none'">
<link rel="stylesheet" href="reader.css"><title>""" + escape(title) + "</title>" +
            ('<script defer src="reader.js"></script>' if script else "") +
            '</head><body><main><header><small>微信 · 离线档案</small><h1>' +
            escape(title) + "</h1></header>" + body + "</main></body></html>")


def forward_page(folder, key, row):
    name = key + "-" + row["id"] + ".html"
    back = key + ".html#" + row["id"]
    lines = ['<a href="%s">← 返回原消息</a>' % back]
    for level, text in child_lines(row["children"]):
        lines.append('<article class="level%d">%s</article>' % (level, escape(text)))
    for warning in row["warnings"]:
        lines.append('<p class="notice">%s</p>' % escape(warning))
    (folder / name).write_text(page("合并转发", "".join(lines)), encoding="utf-8")
    return name


class Pages:
    def __init__(self, folder, key):
        self.folder = folder
        self.key = key
        self.ends = []
        self.rows = []
        self.size = 0

    def add(self, item):
        if item.get("children"):
            item = dict(item, detail=forward_page(self.folder, self.key, item))
        encoded = encode(item).replace("<", "\\u003c").replace(">", "\\u003e")
        size = len(encoded.encode())
        if self.rows and (len(self.rows) >= MAX_ROWS or self.size + size > MAX_BYTES):
            self.flush()
        self.rows.append(encoded)
        self.size += size

    def flush(self):
        if not self.rows:
            return
        self.ends.append((self.ends[-1] if self.ends else 0) + len(self.rows))
        name = "%s-%d.js" % (self.key, len(self.ends))
        (self.folder / name).write_text("window.archivePart=[" + ",\n".join(self.rows) + "];\n", encoding="utf-8")
        self.rows.clear()
        self.size = 0

    def finish(self, title, collection=""):
        self.flush()
        body = """<a href="index.html">← 返回目录</a>
<section id="controls" aria-label="筛选">
<label>搜索正文<input type="search" id="query"></label><label>发言人<input type="search" id="sender"></label>
<label>从<input type="date" id="since"></label><label>到（含）<input type="date" id="until"></label>
<button id="search">筛选</button><button id="reset">全部</button><button id="print">打印全部命中</button></section>
<nav><button id="prev">上一页</button><span id="status" role="status">正在加载…</span><button id="next">下一页</button></nav>
<section id="timeline" data-chat="%s" data-ends="%s" data-collection="%s"></section>""" % (self.key, encode(self.ends), escape(collection))
        (self.folder / (self.key + ".html")).write_text(page(title, body, True), encoding="utf-8")


def render(folder, spool, selection):
    formats = selection.summary["formats"]
    links = []
    with (folder / "resource-report.jsonl").open("x", encoding="utf-8") as report:
        for key, title in selection.titles.items():
            stats = selection.summary["conversations"][key]
            pages = Pages(folder, key) if "html" in formats else None
            with ExitStack() as stack:
                def output(fmt):
                    if fmt in formats:
                        return stack.enter_context((folder / (key + "." + fmt)).open("x", encoding="utf-8"))
                md, data = output("md"), output("jsonl")
                if md:
                    md.write("# " + markdown(title) + "\n\n")
                count = 0
                source = stack.enter_context(regular(spool / key, spool.stat().st_dev, private=True))
                part = hashlib.sha256()
                for count, line in enumerate(source, 1):
                    part.update(line)
                    if count % 100 == 1:
                        check_space(folder, len(line) * 4)
                    row = strict(line)
                    require(row["id"] == "m%d" % count, "选区消息顺序不匹配")
                    if "_reference" in row:
                        target = selection.targets[key].get(row.pop("_reference"))
                        row["reply"] = target if target != row["id"] else None
                    if "media" in row:
                        report.write(encode(dict(chat=key, id=row["id"], **row["media"])) + "\n")
                    for i, child in enumerate(descendants(row.get("children", ())), 1):
                        if "media_status" in child:
                            report.write(encode(dict(chat=key, id=row["id"], child=i, kind=child["kind"],
                                                     status=child["media_status"], files=[])) + "\n")
                    if data:
                        data.write(encode(row) + "\n")
                    if md:
                        write_markdown(md, row)
                    if pages:
                        pages.add(row)
                require(count == stats["messages"] and part.hexdigest() == selection.spool_hashes[key],
                        "暂存消息与冻结选区不匹配")
                if pages:
                    pages.finish(title)
                    links.append('<a class="chat" href="%s.html"><b>%s</b><span>%d 条 →</span></a>' %
                                 (key, escape(title), count))
    if "html" in formats:
        for name in ("reader.js", "reader.css"):
            (folder / name).write_bytes((HERE / name).read_bytes())
        (folder / "index.html").write_text(page("会话目录", "".join(links)), encoding="utf-8")
