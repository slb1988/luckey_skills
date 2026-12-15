"""Checked intake of explicitly classified, standalone new books. Python 3.11+."""
import argparse
from collections import Counter
import csv
from dataclasses import dataclass
import datetime as dt
import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unicodedata
from urllib.parse import quote

import nas

GUIDE = Path('00_书库指南')
FORMATS = {'.pdf', '.epub', '.chm', '.mobi', '.azw', '.azw3', '.djvu', '.cbz', '.cbr', '.txt'}
MANIFEST = '原始文件对照.csv'


def require(condition, message):
    if not condition:
        raise ValueError(message)


def clean(text):
    return unicodedata.normalize('NFKC', text).strip().casefold()


def utc(ns):
    sec, fraction = divmod(ns, 10**9)
    return dt.datetime.fromtimestamp(sec, dt.timezone.utc).strftime('%Y-%m-%dT%H:%M:%S') + f'.{fraction:09d}Z'


def rows(path):
    with path.open(encoding='utf-8-sig', newline='') as stream:
        return list(csv.reader(stream))[1:]


def component(name):
    require(isinstance(name, str) and name and name.isprintable() and name == name.strip()
            and not name.startswith('.') and not any(c in name for c in '/\\:'),
            f'仅接受单个可见文件名：{name!r}')
    return name


def identity(path):
    s = path.lstat()
    require(stat.S_ISREG(s.st_mode) and s.st_size > 0 and s.st_nlink == 1, f'非独立普通文件：{path}')
    return s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns


def digest(path):
    before = identity(path)
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as stream:
        value = hashlib.file_digest(stream, 'sha256').hexdigest()
    require(before == identity(path), f'读取中变化：{path}')
    return value


def catalog(root):
    guide = root / GUIDE
    return rows(guide / '书目.csv'), rows(guide / '文件指纹.csv')


def topics(root):
    return json.loads((root / GUIDE / '主题目录.json').read_text(encoding='utf8'))


@dataclass(frozen=True)
class Book:
    source: Path
    target: Path
    title: str
    evidence: str
    original: tuple
    sha: str

    def original_ok(self):
        require(identity(self.source) == self.original and digest(self.source) == self.sha,
                f'原件已改变：{self.source}')

    def verify_copy(self, root):
        dst = root / self.target
        size, ns = identity(dst)[2:]
        require(size == self.original[2] and digest(dst) == self.sha, f'副本校验失败：{dst}')
        # SMB FILETIME is in 100 ns ticks. The manifest retains all local digits.
        require(ns in (self.original[3], self.original[3] // 100 * 100), f'写入时间不符：{dst}')
        return ns


def inspect(root, source):
    books, files = catalog(root)
    print('候选主类：', json.dumps(topics(root), ensure_ascii=False))
    for path in sorted(source.iterdir()):
        if path.name.startswith('.') or path.is_symlink() or path.suffix.lower() not in FORMATS or not path.is_file():
            print('跳过：', path.name)
            continue
        sha = digest(path)
        print(json.dumps(dict(file=path.name, sha256=sha,
                              same_hash=[r[0] for r in files if r[4] == sha],
                              same_title=[r[:3] for r in books if clean(r[1]) == clean(path.stem)]),
                         ensure_ascii=False))


def prepare(root, source, plan):
    require(isinstance(plan, list) and plan, '必须给出非空的逐书清单')
    require(source.is_dir() and not source.is_symlink() and not source.resolve().is_relative_to(root),
            '快速入口只处理库外来源目录')
    books, files = catalog(root)
    leaves = set(topics(root))
    names = {clean(row[1]): row[0] for row in books}
    hashes = {r[4] for r in files if r[4]}
    paths = {clean(r[0]) for r in files} | {clean(r[2]) for r in books}
    seen = set()
    items = []
    for row in plan:
        require(isinstance(row, dict) and {'file', 'leaf', 'title'} <= row.keys()
                and row.keys() <= {'file', 'leaf', 'title', 'name', 'evidence', 'sha256'}, '清单字段有误')
        leaf, title = row['leaf'], row['title']
        require(isinstance(title, str) and title.strip() and title.isprintable(), '书名无效')
        require(isinstance(leaf, str) and leaf in leaves and not leaf.startswith(('00_', '01_', '90_'))
                and all(not p.startswith('.') for p in Path(leaf).parts), f'不是正式叶子：{leaf}')
        directory = root / leaf
        require(not Path(leaf).is_absolute() and directory.is_dir() and directory.resolve() == directory
                and directory.stat().st_dev == root.stat().st_dev, f'分类目录无效：{leaf}')
        src = source / component(row['file'])
        target = Path(leaf) / component(row.get('name', src.name))
        evidence = row.get('evidence', '')
        require(src.suffix.lower() in FORMATS and src.suffix == target.suffix,
                f'不支持的单文件类型或改变了扩展名：{src.name}')
        require(src.name == target.name or (isinstance(evidence, str) and evidence.strip()), '改名需要书内依据')
        require(clean(title) not in names, f'同书或同名，请核实主类、版本与书包：{title} {names.get(clean(title))}')
        require(clean(str(target)) not in paths and not os.path.lexists(root / target),
                f'目标冲突，不覆盖：{target}')
        original = identity(src)
        sha = digest(src)
        require(sha == row.get('sha256', sha), f'原件与预览不符：{src}')
        require(sha not in hashes and original[:2] not in seen, f'已收录或批内重复，保留原件：{src}')
        seen.add(original[:2])
        names[clean(title)] = leaf
        hashes.add(sha)
        paths.add(clean(str(target)))
        items.append(Book(src, target, title.strip(), evidence or '原名保留', original, sha))
    return items


def tool(root, *args):
    cmd = [sys.executable, '-I', '-B', str(GUIDE / '书库工具.py'), *args]
    result = subprocess.run(cmd, cwd=root, capture_output=True, text=True)
    allowed = (0, 1) if args[0] == 'check' else (0,)
    require(result.returncode in allowed, f'书库工具未完成：{result.stderr.strip()}')
    return result.stdout


def check(root):
    output = tool(root, 'check', '--log')
    report = Path(next(line.removeprefix('报告：') for line in output.splitlines() if line.startswith('报告：')))
    require(report.parent == root / GUIDE / '核对记录', '无法确认核对记录')
    diff = json.loads(report.read_text(encoding='utf8'))['differences']
    print('核对：', dict(Counter(kind for kind, path in diff)), report, flush=True)
    return report, Counter(map(tuple, diff))


def receipt(batch, step, **data):
    with (batch / '执行回执.jsonl').open('a', encoding='utf8') as stream:
        print(json.dumps(dict(step=step, utc=utc(time.time_ns()), **data), ensure_ascii=False), file=stream)
        stream.flush()
        os.fsync(stream.fileno())


def record(root, items, before):
    directory = root / GUIDE / '迁移记录'
    require(directory.is_dir() and directory.resolve() == directory, '迁移记录目录无效')
    batch = Path(tempfile.mkdtemp(prefix=dt.datetime.now().strftime('%Y%m%d-%H%M%S-'), dir=directory))
    print('批次：', batch, flush=True)
    with (batch / MANIFEST).open('x', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(['原相对路径', '新相对路径', '大小_bytes', '原写入时间_UTC', '原mtime_ns',
                         '唯一主题', '原根目录', '书名', 'sha256', '命名依据'])
        for book in items:
            size, ns = book.original[2:]
            writer.writerow([book.source.name, book.target, size, utc(ns), ns, book.target.parent,
                             book.source.parent, book.title, book.sha, book.evidence])
        stream.flush()
        os.fsync(stream.fileno())
    receipt(batch, 'before', report=str(before))
    return batch


def place(root, items, settle):
    for book in items:
        dst = root / book.target
        with os.fdopen(os.open(book.source, os.O_RDONLY | os.O_NOFOLLOW), 'rb') as inp, dst.open('xb') as out:
            shutil.copyfileobj(inp, out, 1024 * 1024)
            out.flush()
            os.fsync(out.fileno())
    # SMB may finish a deferred close after utime. Settle once per batch, not per book.
    time.sleep(settle)
    for book in items:
        dst = root / book.target
        require(identity(dst)[2] == book.original[2], f'写入不完整：{dst}')
        os.utime(dst, ns=(dst.stat().st_atime_ns, book.original[3]), follow_symlinks=False)
        book.verify_copy(root)


def verify(root, items, old):
    expected_books, expected_files = [Counter(map(tuple, table)) for table in old]
    indexes = {}
    for book in items:
        ns = book.verify_copy(root)
        path = str(book.target)
        expected_books[(str(book.target.parent), book.title, path, '文件')] += 1
        expected_files[(path, str(book.original[2]), utc(ns), str(ns), book.sha)] += 1
        parent = Path('书库索引.md')
        for child in [*(d / '索引.md' for d in reversed(book.target.parents) if d != Path('.')), book.target]:
            if parent not in indexes:
                indexes[parent] = (root / parent).read_text(encoding='utf8')
            link = quote(child.relative_to(parent.parent).as_posix(), safe='/-._~')
            require(f']({link})' in indexes[parent], f'索引链接缺失：{parent} → {child}')
            parent = child
    current = [Counter(map(tuple, table)) for table in catalog(root)]
    require(current == [expected_books, expected_files], '书目或指纹不符，或旧记录发生变化')


def check_navigation(root):
    # register publishes both CSVs before rendering. Detect hand-written pages first.
    pages = {Path('书库索引.md'), GUIDE / '索引.md'}
    for leaf in topics(root):
        pages.update(p / '索引.md' for p in (Path(leaf), *Path(leaf).parents) if p != Path('.'))
    for page in pages:
        path = root / page
        require(path.resolve() == path and path.is_relative_to(root), f'导航路径异常：{page}')
        if path.exists():
            with path.open(encoding='utf8') as stream:
                require(stream.readline().startswith('<!-- 书库自动索引 v1；'), f'非托管索引：{page}')


def archive(root, items, keep, ensure_mount, settle=7):
    lock = root / GUIDE / '.book-archive.lock'
    lock.mkdir()
    try:
        check_navigation(root)
        old = catalog(root)
        before, previous = check(root)
        ensure_mount()
        for book in items:
            book.original_ok()
            require(not os.path.lexists(root / book.target), f'目标已存在：{book.target}')
        batch = record(root, items, before)
        place(root, items, settle)
        for book in items:
            tool(root, 'register', str(book.target), '--分类', str(book.target.parent), '--书名=' + book.title)
            receipt(batch, 'registered', target=str(book.target))
        after, differences = check(root)
        require(differences == previous, f'差异有变：对比 {before} 与 {after}，保留原件')
        ensure_mount()
        verify(root, items, old)
        for book in items:
            book.original_ok()
        receipt(batch, 'verified', report=str(after), keep=keep)
        if not keep:
            for book in items:
                book.verify_copy(root)
                book.original_ok()
                book.source.unlink()
                receipt(batch, 'removed', source=str(book.source))
        receipt(batch, 'archived', count=len(items), keep=keep)
        return batch
    finally:
        lock.rmdir()


def refresh(host, batch, mode):
    events = (batch / '执行回执.jsonl').read_text(encoding='utf8').splitlines()
    require(any(json.loads(line)['step'] == 'archived' for line in events), '不是已验收的快速归档批次')
    targets = [row[1] for row in rows(batch / MANIFEST)]
    try:
        nas.pfind(host, mode, targets)
    except RuntimeError as error:
        raise RuntimeError(f'文件已归档，搜索未验收：{error}。仅对 {batch.name} 补验或刷新，不重跑入库') from error
    print(f'PFind 已空闲，{len(targets)} 条目标路径均可检索。')


def main():
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument('--host', required=True, help='已确认的 NAS 主机名或 IP，不含协议、账号和端口')
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument('--connect', action='store_true', help='仅连接和验证共享')
    mode.add_argument('--source', type=Path, help='库外来源目录；不指定清单时只读盘点')
    mode.add_argument('--refresh', metavar='BATCH', help='仅补触发已归档批次的搜索更新')
    mode.add_argument('--verify', metavar='BATCH', help='仅等候并查询已归档批次的搜索结果')
    parser.add_argument('--plan', help='已核实的 JSON 清单；- 表示从 stdin 读取')
    parser.add_argument('--apply', action='store_true', help='执行清单；默认只预览')
    parser.add_argument('--keep-source', action='store_true', help='复制而非移动')
    args = parser.parse_args()
    if (args.plan or args.apply or args.keep_source) and not args.source:
        parser.error('清单和写入参数只能用于 --source')
    if args.apply and not args.plan:
        parser.error('--apply 需要明确的 --plan')
    host = args.host
    root = nas.library(host, args.connect or args.apply or bool(args.refresh))
    if args.connect:
        print('已确认共享：', root)
    elif args.refresh or args.verify:
        batch = root / GUIDE / '迁移记录' / component(args.refresh or args.verify)
        require(batch.resolve() == batch, '批次不能是链接')
        refresh(host, batch, 'refresh' if args.refresh else 'verify')
    elif not args.plan:
        inspect(root, args.source.absolute())
    else:
        plan = json.loads(sys.stdin.read() if args.plan == '-' else Path(args.plan).read_text(encoding='utf8'))
        items = prepare(root, args.source.absolute(), plan)
        for book in items:
            print('复制' if args.keep_source else '移动', book.source, '→', book.target, book.sha)
        if not args.apply:
            return
        nas.pfind(host, 'preflight')
        batch = archive(root, items, args.keep_source, lambda: nas.library(host, False))
        refresh(host, batch, 'refresh')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, RuntimeError, subprocess.SubprocessError, StopIteration) as error:
        sys.exit(f'未完成：{error}。检查已有回执和实际落盘状态，不盲目重跑。')
