"""macOS book share and PFind. Only the env-guard child reads credentials."""
import http.client
import json
from pathlib import Path
import re
import subprocess
import sys
import time
from urllib.parse import unquote, urlencode

VOLUME = Path('/Volumes/ArchivedDocuments')
VAULT = Path(__file__).resolve().parents[4]
HELPER = VAULT / '.pi/extensions/env-guard/helper.py'
ERRORS = {
    41: '认证未通过', 49: '更新任务尚未结束', 50: '服务响应异常',
    51: '未找到 ArchivedDocuments 搜索根', 52: '无法确认更新状态',
    53: '服务报告更新失败', 61: '未搜到全部目标路径', 82: '连接失败或超时',
}


def mounted(host):
    output = subprocess.check_output(['/sbin/mount', '-t', 'smbfs'], text=True)
    for line in output.splitlines():
        source, _, target = line.partition(' on ')
        server, _, share = source.removeprefix('//').partition('/')
        server = server.split('@')[-1].casefold()
        if target.startswith(str(VOLUME) + ' ('):
            if (server, share) != (host.casefold(), VOLUME.name):
                raise ValueError('共享挂载点已被其他服务器或共享占用')
            return True
        if share == VOLUME.name:
            raise ValueError('同名共享已挂在别处，请先确认实际路径')
    return False


def library(host, connect):
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]*', host):
        raise ValueError('只接受已确认的 NAS 主机名或 IP')
    if not mounted(host):
        if not connect:
            raise ValueError('尚未挂载；获准连接后执行 --connect')
        subprocess.run(['/usr/bin/osascript', '-e', 'on run argv',
                        '-e', 'mount volume (item 1 of argv)', '-e', 'end run',
                        f'smb://{host}/{VOLUME.name}'], check=True, timeout=60,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if not mounted(host):
            raise ValueError('未在预期挂载点找到指定的 SMB 共享')
    root = VOLUME / 'Books'
    guide = root / '00_书库指南'
    entry = VOLUME / '书库索引.md'
    for path in (entry, root / 'AGENTS.md', root / '书库索引.md',
                 *(guide / name for name in ('书库工具.py', '分类规则.md', '文件指纹.csv',
                                             '书目.csv', '主题目录.json'))):
        if not path.is_file() or path.resolve() != path or path.stat().st_dev != VOLUME.stat().st_dev:
            raise ValueError(f'管理文件缺失或不在本卷：{path}')
    for path in (guide / '迁移记录', guide / '核对记录'):
        if not path.is_dir() or path.resolve() != path or path.stat().st_dev != VOLUME.stat().st_dev:
            raise ValueError(f'管理目录缺失或不在本卷：{path}')
    if '(Books/书库索引.md)' not in unquote(entry.read_text(encoding='utf8')):
        raise ValueError('卷入口未指向这个 Books')
    return root


def pfind(host, mode, targets=()):
    """Guard suppresses child output; expose only the public, fixed result categories."""
    child = [sys.executable, '-I', '-B', str(Path(__file__).resolve()), host, mode, *targets]
    cmd = [sys.executable, '-B', str(HELPER), 'pipe', 'PFIND_TOKEN', '--', *child]
    rc = subprocess.run(cmd, cwd=VAULT, capture_output=True).returncode
    if rc:
        raise RuntimeError('PFind：' + ERRORS.get(rc, '检查本机 env-guard 和 PFIND_TOKEN 配置'))


def strings(obj):
    if isinstance(obj, str):
        yield unquote(obj)
    elif isinstance(obj, dict):
        for value in obj.values():
            yield from strings(value)
    elif isinstance(obj, list):
        for value in obj:
            yield from strings(value)


def running(snapshot):
    for info in (snapshot, *(snapshot.get(k) for k in ('update', 'progress', 'job', 'current'))):
        if not isinstance(info, dict):
            continue
        state = str(info.get('status', info.get('state', ''))).casefold()
        if state in ('failed', 'error', 'aborted'):
            raise SystemExit(53)
        for key in ('running', 'is_running', 'updating', 'in_progress', 'active'):
            if isinstance(info.get(key), bool):
                return info[key]
        if state in ('running', 'updating', 'started', 'queued', 'pending', 'starting', 'in_progress'):
            return True
        if state in ('idle', 'finished', 'ok', 'done', 'completed', 'success', 'succeeded', 'complete', 'ready'):
            return False
    raise SystemExit(52)


def indexed(get, target, root_id):
    suffix = 'Books/' + target
    offset = 0
    while offset < 1000:
        params = dict(q=Path(target).name, limit=100, offset=offset)
        if root_id is not None:
            params['root'] = root_id
        result = get('search?' + urlencode(params))
        for path in strings(result):
            if path == suffix or path.endswith('/' + suffix):
                return True
        nxt = result.get('next_offset')
        if nxt is None:
            return False
        if type(nxt) is not int or nxt <= offset:
            raise SystemExit(50)
        offset = nxt
    return False


def update(request, mode, targets):
    roots = request('status').get('roots', [])
    if isinstance(roots, dict):
        roots = [{'key': k, 'info': v} for k, v in roots.items()]
    matches = [r for r in roots if any(VOLUME.name.casefold() in v.casefold() for v in strings(r))]
    if not matches:
        raise SystemExit(51)
    root = matches[0]
    if isinstance(root, dict) and root.get('available') is False:
        raise SystemExit(51)
    root_id = root.get('id') if isinstance(root, dict) and len(matches) == 1 else None
    if mode == 'preflight':
        running(request('update'))
        return
    if mode not in ('refresh', 'verify') or not targets:
        raise SystemExit(50)
    if mode == 'refresh':
        request('update', post=True)
    stop = time.monotonic() + 300
    while running(request('update')):
        if time.monotonic() >= stop:
            raise SystemExit(49)
        time.sleep(5)
    if not all(indexed(request, target, root_id) for target in targets):
        raise SystemExit(61)


def main():
    host, mode, *targets = sys.argv[1:]
    bearer = sys.stdin.buffer.read()
    if not bearer or b'\r' in bearer or b'\n' in bearer:
        raise SystemExit(41)

    def request(path, post=False):
        conn = http.client.HTTPConnection(host, 8787, timeout=15)
        try:
            conn.request('POST' if post else 'GET', '/api/v1/' + path,
                         body=b'' if post else None, headers={'Authorization': b'Bearer ' + bearer})
            response = conn.getresponse()
            if response.status in (401, 403):
                raise SystemExit(41)
            if post and response.status in (202, 409):
                return
            if post or response.status != 200:
                raise SystemExit(50)
            return json.loads(response.read(4 * 1024 * 1024))
        finally:
            conn.close()

    update(request, mode, targets)


if __name__ == '__main__':
    try:
        main()
    except (OSError, http.client.HTTPException):
        sys.exit(82)
    except (ValueError, TypeError, AttributeError):
        sys.exit(50)
