"""Inspect or update the four Markdown annotation targets (Python 3.9+)."""
import argparse
import codecs
import json
import os
from pathlib import Path, PureWindowsPath
import re
import stat
import sys
import tempfile
from dataclasses import dataclass

RECIPE = Path(__file__).resolve().parents[1] / 'references' / 'markdown-annotations.md'
# Ownership marker already written into user configs. Keep the skill's former
# name here: changing it would make existing installs look unmanaged.
TAG = 'llm-env-init:markdown-annotations'
STRING = r'"(?:[^"\\]|\\.)*"'
DELETE = object()
ANTIGRAVITY_FRONTMATTER = (
    '---\n'
    'trigger: glob\n'
    'globs: "*.md, **/*.md"\n'
    'description: "处理 Markdown 稿件中的 {==原文==}{>>改：/问：<<} 批注规则"\n'
    '---\n'
)


class Conflict(ValueError):
    pass


def spec():
    fences = re.findall(r'^```(json|markdown)\n(.*?)\n```$', RECIPE.read_text(encoding='utf-8'), re.M | re.S)
    if [k for k, _ in fences] != ['json', 'markdown', 'markdown']:
        raise Conflict('配方围栏不完整')
    return json.loads(fences[0][1]), fences[1][1], fences[2][1]


def jsonc_array(text):
    # Mask only comment tokens; offsets still address the original file.
    tokens = STRING + r'|//[^\r\n]*|/\*[\s\S]*?\*/'
    clean = re.sub(tokens, lambda m: re.sub(r'[^\r\n]', ' ', m[0]) if m[0].startswith('/') else m[0], text)
    def trailing(m):
        if m[0] == ',':
            i = m.start() - 1
            while i >= 0 and clean[i].isspace():
                i -= 1
            if i >= 0 and clean[i] not in '[{,:':
                return ' '
        return m[0]

    strict = re.sub(STRING + r'|,(?=\s*[}\]])', trailing, clean)

    def unique(pairs):
        out = dict(pairs)
        if len(out) != len(pairs):
            raise Conflict('JSONC 有重名字段')
        return out

    def invalid(_):
        raise Conflict('JSONC 包含无效常量')

    data = json.loads(strict, object_pairs_hook=unique, parse_constant=invalid)
    if not isinstance(data, list) or any(not isinstance(x, dict) for x in data):
        raise Conflict('keybindings.json 顶层应为对象数组')
    return data, clean.index('[') + 1


def competes(entry):
    key = str(entry.get('key', '')).lower().strip().split()
    if not key or key[0] not in {'alt+m', 'option+m', 'alt+[keym]', 'option+[keym]'}:
        return False
    # Only prove disjointness for simple conjunctions, not arbitrary when clauses.
    when = str(entry.get('when', ''))
    if not any(s in when for s in ('||', '(', ')', '/', '"', "'")):
        for clause in when.split('&&'):
            lang = re.fullmatch(r'\s*editorLangId\s*==\s*([\w-]+)\s*', clause)
            if lang and lang[1] != 'markdown':
                return False
    return True


def binding_edit(text, action, desired, nl):
    data, pos = jsonc_array(text)
    obj = '\n'.join('  ' + s for s in json.dumps(desired, ensure_ascii=False, indent=2).splitlines())
    block = ('\n  /* ' + TAG + ' begin */\n' + obj + ',\n  /* ' + TAG + ' end */\n').replace('\n', nl)
    owns = TAG in text
    matches = [entry for entry in data if competes(entry)]
    if owns and (text.count(TAG) != 2 or text.count(block) != 1 or matches.count(desired) != 1):
        raise Conflict('托管快捷键被修改，不替换或删除')
    if action == 'uninstall':
        return ('撤销托管快捷键', text.replace(block, '', 1)) if owns else ('非本项添加或已卸载，保留', None)
    if matches == [desired]:
        return '已就绪', None
    if matches:
        raise Conflict('Alt+M 已有相同或可能重叠的绑定')
    after = text[:pos] + block + text[pos:]
    if jsonc_array(after)[0].count(desired) != 1:
        raise Conflict('新增后 JSONC 验证失败')
    return '新增选区快捷键及归属注释', after


def section(text):
    headings, fence, offset = [], '', 0
    for line in text.splitlines(keepends=True):
        body = line.rstrip('\r\n')
        delim = re.match(r'^ {0,3}(`{3,}|~{3,})(.*)$', body)
        if fence:
            if delim and not delim[2].strip() and delim[1][0] == fence[0] and len(delim[1]) >= len(fence):
                fence = ''
        elif delim:
            fence = delim[1]
        elif re.match(r'^ {0,3}#{1,2}(?:\s|$)', body):
            headings.append((offset, body.strip()))
        offset += len(line)
    matches = [i for i, (_, h) in enumerate(headings) if re.fullmatch(r'##\s+Markdown 批注(?:\s+#+)?', h)]
    if len(matches) > 1 or fence:
        raise Conflict('批注节不唯一或文档有未闭合代码围栏')
    if matches:
        i = matches[0]
        start = headings[i][0]
        end = headings[i + 1][0] if i + 1 < len(headings) else len(text)
        return start, start + len(text[start:end].rstrip('\r\n'))
    return None


def rule_edit(text, action, current, legacy, nl):
    span = section(text)
    current, legacy = (s.replace('\n', nl) for s in (current, legacy))

    def block(kind):
        lead = '' if kind == 'upgrade' else nl * int(kind[-1])
        trail = '' if kind == 'upgrade' else nl
        return lead + '<!-- ' + TAG + ' ' + kind + ' -->' + nl + current + nl + '<!-- ' + TAG + ' end -->' + trail

    if TAG in text:
        for kind in ('upgrade', 'add0', 'add1', 'add2'):
            owned = block(kind)
            if (span and text.count(TAG) == 2 and owned in text
                    and span[0] == text.index(owned) + owned.index(current)):
                if action == 'uninstall':
                    return '还原托管批注节', text.replace(owned, legacy if kind == 'upgrade' else '', 1)
                return '已就绪', None
        raise Conflict('托管章节被修改，不替换或删除')
    if action == 'uninstall':
        return '非本项添加或已卸载，保留', None
    if span:
        a, b = span
        if text[a:b] == current:
            return '已就绪', None
        if text[a:b] == legacy:
            return '升级已知旧节（可还原）', text[:a] + block('upgrade') + text[b:]
        raise Conflict('同名章节与已知版本不同')
    gap = 0 if not text or text.endswith(nl * 2) else 1 if text.endswith(nl) else 2
    return '追加批注节及归属注释', text + block('add' + str(gap))


def antigravity_rule_edit(text, action, current, nl):
    fm = ANTIGRAVITY_FRONTMATTER.replace('\n', nl)
    body = current.replace('\n', nl)
    plain = fm + nl + body + nl
    managed = fm + nl + '<!-- ' + TAG + ' file -->' + nl + body + nl + '<!-- ' + TAG + ' end -->' + nl
    if TAG in text:
        if text == managed:
            if action == 'uninstall':
                return '删除托管规则文件', DELETE
            return '已就绪', None
        raise Conflict('托管规则文件被修改，不替换或删除')
    if action == 'uninstall':
        return '非本项添加或已卸载，保留', None
    if not text:
        return '创建规则文件及归属注释', managed
    if text == plain:
        return '已就绪', None
    raise Conflict('规则文件已存在且非本项托管')


def default_keys(platform, home, appdata):
    if platform == 'darwin':
        return home / 'Library/Application Support/Code/User/keybindings.json'
    if platform == 'win32' and appdata:
        return PureWindowsPath(appdata) / 'Code/User/keybindings.json'
    return None


@dataclass
class Change:
    name: str
    path: Path
    before: object
    after: object


def existing(path):
    try:
        st = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
        raise Conflict('不是独立普通文件，保留原状')
    return path.read_bytes()


def save(c):
    if existing(c.path) != c.before:
        raise Conflict('检查后文件已变化，请重新列计划')
    if c.after is DELETE:
        c.path.unlink()
        if existing(c.path) is not None:
            raise Conflict('删除后文件仍存在')
        return
    if not c.path.parent.exists():
        c.path.parent.mkdir()
    # Prepare beside the target so a failed write cannot truncate the original.
    mode = stat.S_IMODE(c.path.stat().st_mode) if c.before is not None else None
    with tempfile.NamedTemporaryFile(dir=c.path.parent, delete=False) as fh:
        tmp = Path(fh.name)
    try:
        tmp.write_bytes(c.after)
        if mode is not None:
            tmp.chmod(mode)
        if existing(c.path) != c.before:
            raise Conflict('写入前文件已变化，请重新列计划')
        os.replace(tmp, c.path)
        if existing(c.path) != c.after:
            raise Conflict('写入后读回不一致')
    finally:
        if tmp.exists():
            tmp.unlink()


def run(args):
    home = Path.home()
    key = args.keybindings or default_keys(sys.platform, home, os.environ.get('APPDATA'))
    codex = Path(os.environ.get('CODEX_HOME') or home / '.codex')
    claude = Path(os.environ.get('CLAUDE_CONFIG_DIR') or home / '.claude')
    antigravity = home / '.gemini' / 'config'
    targets = [
        ('VS Code', Path(key) if key else None, None),
        ('Codex', codex / 'AGENTS.md', codex),
        ('Claude Code', claude / 'CLAUDE.md', claude),
        ('Antigravity', antigravity / 'rules' / 'markdown-annotations.md', antigravity),
    ]
    desired, current, legacy = spec()
    changes, blocked = [], False
    for name, path, host_dir in targets:
        try:
            if path is None:
                raise Conflict('无已知默认路径；请指定 --keybindings')
            if not path.is_absolute() or (name == 'VS Code' and path.name != 'keybindings.json'):
                raise Conflict('应指定绝对目标路径，快捷键文件名必须为 keybindings.json')
            root_dir = host_dir if host_dir is not None else path.parent
            if root_dir.is_symlink() or path.parent.is_symlink() or path.is_symlink():
                raise Conflict('配置路径是链接，请确认实际目标')
            if not root_dir.is_dir():
                if (args.keybindings and name == 'VS Code') or root_dir.exists():
                    raise Conflict('目标目录不存在或不是目录')
                print(f'{name} | {path} | 未发现宿主配置目录，跳过')
                continue
            if path.parent != root_dir and path.parent.exists() and not path.parent.is_dir():
                raise Conflict('目标目录不存在或不是目录')
            if name == 'VS Code' and not args.keybindings and not args.default_profile:
                profiles = path.parent / 'profiles'
                candidates = sorted(p / 'keybindings.json' for p in profiles.iterdir() if p.is_dir()) if profiles.is_dir() else []
                if candidates:
                    raise Conflict('有自定义 Profile，请指定 --keybindings 或确认 --default-profile；候选：'
                                   + '；'.join(map(str, [path, *candidates])))
            override = codex / 'AGENTS.override.md'
            if name == 'Codex' and (override.is_symlink() or (override.exists() and override.stat().st_size)):
                raise Conflict('存在全局 AGENTS.override.md，不能假设 AGENTS.md 生效')
            before = existing(path)
            if before is None and args.action == 'uninstall':
                print(f'{name} | {path} | 文件不存在，无需卸载')
                continue
            raw = before if before is not None else (('[]' + os.linesep).encode() if name == 'VS Code' else b'')
            bom = codecs.BOM_UTF8 if raw.startswith(codecs.BOM_UTF8) else b''
            text = raw[len(bom):].decode('utf-8')
            nl = '\r\n' if '\r\n' in text else ('\n' if '\n' in text else os.linesep)
            if name == 'VS Code':
                msg, after = binding_edit(text, args.action, desired, nl)
                if after is not None:
                    jsonc_array(after)
            elif name == 'Antigravity':
                msg, after = antigravity_rule_edit(text, args.action, current, nl)
            else:
                msg, after = rule_edit(text, args.action, current, legacy, nl)
            print(f'{name} | {path} | {msg}')
            if after is DELETE:
                changes.append(Change(name, path, before, DELETE))
            elif after is not None:
                changes.append(Change(name, path, before, bom + after.encode('utf-8')))
        except (ValueError, OSError) as exc:
            # Never echo arbitrary configuration values.
            detail = str(exc) if isinstance(exc, Conflict) else type(exc).__name__
            print(f'{name} | {path} | 冲突：{detail}')
            blocked = True
    if blocked:
        print('存在冲突；本项零写入。')
        return 2
    if args.action == 'check':
        print(f'待改 {len(changes)}；只读。')
        return 0
    for change in changes:
        save(change)
        print(f'已删除：{change.path}' if change.after is DELETE else f'已写入：{change.path}')
    print(f'实际写入 {len(changes)}。')
    return 0


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=['check', 'apply', 'uninstall'])
    opts = parser.add_mutually_exclusive_group()
    opts.add_argument('--keybindings', type=Path)
    opts.add_argument('--default-profile', action='store_true')
    try:
        sys.exit(run(parser.parse_args()))
    except (Conflict, OSError) as error:
        sys.exit(f'已停止：{error}')
