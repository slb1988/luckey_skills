"""Run with python3 -B -m unittest discover -s <skill>/tests -v.

Set LLM_ENV_INIT_FIXTURE_SOURCE to the template repository to exercise its real
link helper; optionally set PI_TEMPLATES_LOADER to Pi's prompt-templates.js.
Only fixtures under TemporaryDirectory are ever passed to mutating commands.
"""
import codecs
import json
import os
from pathlib import Path, PureWindowsPath
import shutil
import subprocess
import sys
import tempfile
import unittest

SKILL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SKILL / 'scripts'))
import annotations as ann


def snapshot(root):
    items = {}
    for base, dirs, files in os.walk(root, followlinks=False):
        for name in dirs + files:
            p = Path(base, name)
            st = p.lstat()
            value = os.readlink(p) if p.is_symlink() else None if p.is_dir() else p.read_bytes()
            items[str(p.relative_to(root))] = (st.st_ino, st.st_mtime_ns, value)
    return items


class Fixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.home = self.root / 'user home'
        appdata = self.home / 'AppData/Roaming'
        self.keys = (appdata / 'Code/User/keybindings.json' if sys.platform == 'win32'
                     else self.home / 'Library/Application Support/Code/User/keybindings.json')
        self.codex = self.home / '.codex/AGENTS.md'
        self.claude = self.home / '.claude/CLAUDE.md'
        self.antigravity = self.home / '.gemini/config/rules/markdown-annotations.md'
        for p in (self.keys, self.codex, self.claude):
            p.parent.mkdir(parents=True)
        self.antigravity.parent.parent.mkdir(parents=True)
        self.env = dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home), APPDATA=str(appdata),
                        CODEX_HOME=str(self.codex.parent), CLAUDE_CONFIG_DIR=str(self.claude.parent),
                        PYTHONDONTWRITEBYTECODE='1')
        self.desired, self.current, self.legacy = ann.spec()

    def command(self, *argv, rc=0):
        proc = subprocess.run(argv, env=self.env, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        msg = proc.stdout.decode('utf-8', errors='replace')
        self.assertEqual(proc.returncode, rc, msg)
        return msg

    def md(self, action, *opts, rc=0):
        if sys.platform not in ('darwin', 'win32') and not opts:
            opts = ('--keybindings', str(self.keys))
        return self.command(sys.executable, '-B', str(SKILL / 'scripts/annotations.py'), action, *opts, rc=rc)

    def test_check_no_write_and_platform_paths(self):
        before = snapshot(self.root)
        self.assertIn('待改 4', self.md('check'))
        self.assertFalse(self.antigravity.parent.exists())
        self.assertEqual(before, snapshot(self.root))
        self.assertEqual(ann.default_keys('darwin', self.home, None), self.home / 'Library/Application Support/Code/User/keybindings.json')
        path = ann.default_keys('win32', PureWindowsPath('C:/Users/test'), 'D:/Roaming Data')
        self.assertEqual(path, PureWindowsPath('D:/Roaming Data/Code/User/keybindings.json'))

    def test_explicit_profile_wins(self):
        profile = self.keys.parent / 'profiles/test-id/keybindings.json'
        profile.parent.mkdir(parents=True)
        if sys.platform in ('darwin', 'win32'):
            self.assertIn('有自定义 Profile', self.md('apply', rc=2))
            self.assertFalse(self.claude.exists())
            self.assertIn(str(self.keys), self.md('check', '--default-profile'))
        self.md('apply', '--keybindings', str(profile))
        self.assertTrue(profile.is_file())
        self.assertFalse(self.keys.exists())

    def test_apply_twice_and_uninstall_only_owned_bytes(self):
        keys = codecs.BOM_UTF8 + b'[ // keep\r\n {"key":"alt+m","command":"other","when":"editorLangId == python"}, /* keep */\r\n]\r\n'
        codex = ('# local\r\n\r\n' + self.legacy.replace('\n', '\r\n') + '\r\n\r\n## next\r\nkeep\r\n').encode()
        claude = ('# own\n\n' + self.current + '\n').encode()
        for p, data in zip((self.keys, self.codex, self.claude), (keys, codex, claude)):
            p.write_bytes(data)
        stamp = self.claude.stat().st_mtime_ns
        self.assertIn('实际写入 3', self.md('apply'))
        data, _ = ann.jsonc_array(self.keys.read_bytes().decode('utf-8-sig'))
        self.assertEqual(data[0], self.desired)
        self.assertIn(b'/* keep */', self.keys.read_bytes())
        self.assertIn(self.current.replace('\n', '\r\n').encode(), self.codex.read_bytes())
        self.assertEqual((self.claude.read_bytes(), self.claude.stat().st_mtime_ns), (claude, stamp))
        ag_text = self.antigravity.read_text(encoding='utf-8')
        self.assertTrue(ag_text.startswith('---\ntrigger: glob\nglobs: "*.md, **/*.md"\n'))
        self.assertIn(self.current, ag_text)
        before = snapshot(self.root)
        self.assertIn('实际写入 0', self.md('apply'))
        self.assertEqual(snapshot(self.root), before)
        self.md('uninstall')
        self.assertEqual([p.read_bytes() for p in (self.keys, self.codex, self.claude)], [keys, codex, claude])
        self.assertFalse(self.antigravity.exists())
        self.assertTrue(self.antigravity.parent.is_dir())
        before = snapshot(self.root)
        self.md('uninstall')
        self.assertEqual(snapshot(self.root), before)

    def test_existing_shortcut_and_code_example_are_not_claimed(self):
        self.keys.write_text(json.dumps([self.desired]), encoding='utf-8')
        sample = '# local\n\n~~~md\n## Markdown 批注\n这是示例。\n~~~\n'
        self.claude.write_text(sample, encoding='utf-8')
        self.md('apply')
        self.md('uninstall')
        self.assertEqual(self.keys.read_text(encoding='utf-8'), json.dumps([self.desired]))
        self.assertEqual(self.claude.read_text(encoding='utf-8'), sample)

    def test_conflict_blocks_all_annotation_writes(self):
        for content in ('[{"key":"alt+m","command":"other"}]', '[,]', '[/* unclosed', '[{"key":"a","key":"b"}]'):
            with self.subTest(content=content):
                self.keys.write_text(content, encoding='utf-8')
                before = snapshot(self.root)
                self.assertIn('冲突', self.md('apply', rc=2))
                self.assertEqual(snapshot(self.root), before)

    def test_changed_managed_content_and_override_are_preserved(self):
        self.md('apply')
        self.claude.write_text(self.claude.read_text(encoding='utf-8').replace('不必另等指令', '本地修改'), encoding='utf-8')
        before = snapshot(self.root)
        self.md('uninstall', rc=2)
        self.assertEqual(snapshot(self.root), before)
        (self.codex.parent / 'AGENTS.override.md').write_text('local', encoding='utf-8')
        self.assertIn('存在全局 AGENTS.override.md', self.md('check', rc=2))

    def test_missing_host_not_created(self):
        self.codex.parent.rmdir()
        self.antigravity.parent.parent.rmdir()
        self.assertIn('跳过', self.md('apply'))
        self.assertFalse(self.codex.parent.exists())
        self.assertFalse(self.antigravity.parent.parent.exists())

    def test_antigravity_unmanaged_and_modified_rules(self):
        self.antigravity.parent.mkdir()
        plain = ann.ANTIGRAVITY_FRONTMATTER + '\n' + self.current + '\n'
        self.antigravity.write_text(plain, encoding='utf-8')
        stamp = self.antigravity.stat().st_mtime_ns
        self.md('apply')
        self.assertEqual((self.antigravity.read_text(encoding='utf-8'), self.antigravity.stat().st_mtime_ns), (plain, stamp))
        self.md('uninstall')
        self.assertEqual(self.antigravity.read_text(encoding='utf-8'), plain)
        self.antigravity.write_text('---\ntrigger: always_on\n---\n# custom\n', encoding='utf-8')
        before = snapshot(self.root)
        self.assertIn('非本项托管', self.md('apply', rc=2))
        self.assertEqual(snapshot(self.root), before)
        self.antigravity.unlink()
        self.md('apply')
        self.antigravity.write_text(self.antigravity.read_text(encoding='utf-8').replace('不必另等指令', '本地修改'), encoding='utf-8')
        before = snapshot(self.root)
        self.assertIn('托管规则文件被修改', self.md('uninstall', rc=2))
        self.assertEqual(snapshot(self.root), before)

    @unittest.skipUnless(os.environ.get('LLM_ENV_INIT_FIXTURE_SOURCE') and shutil.which('node'), 'template source and Node required')
    def test_real_link_helper_with_isolated_home_and_repo(self):
        src = Path(os.environ['LLM_ENV_INIT_FIXTURE_SOURCE']).resolve()
        repo = self.root / 'template source'
        rel = Path('.claude/hooks/ensure-pi-commands-link.mjs')
        helper = repo / rel
        helper.parent.mkdir(parents=True)
        shutil.copyfile(src / rel, helper)
        global_dir = repo / '.pi/global-prompts'
        project_dir = repo / '.pi/prompts'
        global_dir.mkdir(parents=True)
        project_dir.mkdir()
        for p in (src / '.pi/global-prompts').glob('*.md'):
            shutil.copyfile(p, global_dir / p.name)
        for p in (src / '.pi/prompts').glob('opsx-*.md'):
            shutil.copyfile(p, project_dir / p.name)
        agentdir = self.home / '.pi/agent'
        agentdir.mkdir(parents=True)
        link = lambda mode: self.command('node', str(helper), mode)
        before = snapshot(self.root)
        self.assertEqual(link('--check').count('missing'), 3)
        self.assertEqual(snapshot(self.root), before)
        self.md('apply')
        self.assertEqual(link('--user').count('created'), 3)
        targets = {repo / '.claude/commands/pi': project_dir, agentdir / 'prompts': global_dir,
                   self.home / '.claude/commands/pi': global_dir}
        for p, target in targets.items():
            self.assertEqual(p.resolve(), target.resolve())
        before = snapshot(self.root)
        self.assertIn('实际写入 0', self.md('apply'))
        self.assertEqual(link('--user').count('none'), 3)
        self.md('apply')
        self.assertEqual(snapshot(self.root), before)
        loader = os.environ.get('PI_TEMPLATES_LOADER')
        if loader:
            js = ('const {loadPromptTemplates}=await import(process.argv[1]);'
                  'const {templates,diagnostics}=loadPromptTemplates({cwd:process.argv[2],agentDir:process.argv[3],'
                  'promptPaths:[],includeDefaults:true});if(diagnostics.length)process.exit(1);'
                  'console.log(JSON.stringify(templates.map(t=>t.name).sort()));')
            common = sorted(p.stem for p in global_dir.glob('*.md'))
            self.assertTrue({'absorb','restate-first','verify-first','book-to-audio'} <= set(common))
            for cwd, expected in ((repo, common + [p.stem for p in project_dir.glob('*.md')]), (self.root, common)):
                loaded = self.command('node', '--input-type=module', '-e', js, Path(loader).resolve().as_uri(), str(cwd), str(agentdir))
                self.assertEqual(json.loads(loaded), sorted(expected))
        link('--remove-user')
        self.assertEqual((repo / '.claude/commands/pi').resolve(), project_dir)
        self.assertFalse(os.path.lexists(agentdir / 'prompts'))
        before = snapshot(self.root)
        self.assertEqual(link('--remove-user').count('none'), 2)
        self.assertEqual(snapshot(self.root), before)
        foreign = self.root / 'foreign directory'
        foreign.mkdir()
        self.command('node', '-e', "require('fs').symlinkSync(process.argv[1],process.argv[2],'junction')", str(foreign), str(agentdir / 'prompts'))
        before = snapshot(self.root)
        self.assertIn('foreign', link('--check'))
        self.assertEqual(snapshot(self.root), before)
        self.assertEqual((agentdir / 'prompts').resolve(), foreign)
        project_link = repo / '.claude/commands/pi'
        self.command('node', '-e', "const fs=require('fs');fs.unlinkSync(process.argv[2]);fs.symlinkSync(process.argv[1],process.argv[2],'junction')", str(foreign), str(project_link))
        before = snapshot(self.root)
        states = {line.split()[0]: line.split()[1] for line in link('--check').splitlines()}
        self.assertEqual((states['project'], states['pi-user']), ('foreign', 'foreign'))
        self.assertEqual(project_link.resolve(), foreign)
        self.assertEqual(snapshot(self.root), before)


if __name__ == '__main__':
    unittest.main()
