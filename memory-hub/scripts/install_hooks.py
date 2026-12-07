#!/usr/bin/python3
"""Install and verify Memory Hub hooks for Claude Code, Codex, Pi, and Antigravity."""

from __future__ import annotations

import argparse
import json
import os
import queue
import re
import selectors
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


SKILL_DIR = Path(__file__).resolve().parent.parent
MEMORY_HOOK = SKILL_DIR / "scripts" / "memory_hook.py"
PI_TEMPLATE = SKILL_DIR / "assets" / "pi-memory-hub.ts"
ALIAS_TEMPLATE = SKILL_DIR / "assets" / "project-aliases.json"
ALIAS_FILENAME = "project-aliases.json"
PROJECT_FILENAME = "project-aliases.local.json"
PROJECT_ID_RE = re.compile(r"[^A-Za-z0-9._:-]+")
MANAGED_COMMAND_MARKER = "memory-hub/scripts/memory_hook.py"
ANTIGRAVITY_MANAGED_GROUP = "memory-hub"
ANTIGRAVITY_LEGACY_ADAPTER_MARKER = "hooks/antigravity/adapter.py"
DEFAULT_HUB_URL = "https://luckeyhome.site/memory-hub/agent-api"

PROFILE_BLOCK_BEGIN = "# >>> memory-hub identity >>>"
PROFILE_BLOCK_END = "# <<< memory-hub identity <<<"


class InstallError(RuntimeError):
    pass


def default_python() -> str:
    return "/usr/bin/python3" if Path("/usr/bin/python3").is_file() else sys.executable


def python_command(*args: str) -> str:
    parts = [default_python(), str(MEMORY_HOOK), *args]
    if os.name == "nt":
        # claude 经 Git Bash 执行 hook，未加引号的反斜杠路径会被 bash 吃掉；正斜杠 cmd/bash 通用。
        # cmd 不识别 shlex.join 的 POSIX 单引号，故用 list2cmdline 双引号形式。
        parts = [part.replace("\\", "/") for part in parts]
        return subprocess.list2cmdline(parts)
    return shlex.join(parts)


def desired_hooks(agent: str) -> Dict[str, Dict[str, Any]]:
    if agent not in ("claude", "codex"):
        raise ValueError("unsupported JSON hook agent: %s" % agent)
    session_end_timeout = 3 if agent == "codex" else 120
    hooks: Dict[str, Dict[str, Any]] = {
        # 首轮召回：UserPromptSubmit 拿首个 prompt 做 focused recall，stdout 注入上下文。
        # once-per-session 与 fail-open 由 recall 子命令内部保证（marker + 恒 exit 0）。
        "UserPromptSubmit": {
            "type": "command",
            "command": python_command("recall", "--source", agent),
            "timeout": 130,
        },
        "Stop": {
            "type": "command",
            "command": python_command("capture", "--source", agent),
            "timeout": 120,
        },
        "SessionEnd": {
            "type": "command",
            "command": python_command("capture", "--source", agent),
            "timeout": session_end_timeout,
        },
    }
    if agent == "codex":
        hooks["Stop"]["statusMessage"] = "Archiving session to Memory Hub"
    return hooks


def is_managed_handler(handler: Any) -> bool:
    return (
        isinstance(handler, dict)
        and isinstance(handler.get("command"), str)
        and MANAGED_COMMAND_MARKER in handler["command"].replace("\\", "/")
    )


def load_json_object(path: Path) -> Dict[str, Any]:
    if not path.exists():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as error:
        raise InstallError("cannot read valid JSON from %s: %s" % (path, error))
    if not isinstance(value, dict):
        raise InstallError("expected a JSON object in %s" % path)
    return value


def remove_managed_handlers(data: Dict[str, Any]) -> None:
    hooks = data.get("hooks")
    if hooks is None:
        data["hooks"] = {}
        return
    if not isinstance(hooks, dict):
        raise InstallError("top-level hooks must be an object")
    for event in list(hooks):
        groups = hooks[event]
        if not isinstance(groups, list):
            raise InstallError("hooks.%s must be an array" % event)
        retained_groups = []
        for group in groups:
            if not isinstance(group, dict):
                raise InstallError("hooks.%s entries must be objects" % event)
            handlers = group.get("hooks")
            if not isinstance(handlers, list):
                raise InstallError("hooks.%s[].hooks must be an array" % event)
            retained = [handler for handler in handlers if not is_managed_handler(handler)]
            if retained:
                copied = dict(group)
                copied["hooks"] = retained
                retained_groups.append(copied)
        if retained_groups:
            hooks[event] = retained_groups
        else:
            del hooks[event]


def render_json_hooks(existing: Dict[str, Any], agent: str) -> Dict[str, Any]:
    data = json.loads(json.dumps(existing))
    remove_managed_handlers(data)
    hooks = data.setdefault("hooks", {})
    for event, handler in desired_hooks(agent).items():
        hooks.setdefault(event, []).append({"hooks": [handler]})
    return data


def atomic_write(path: Path, content: str, mode: int = 0o600) -> bool:
    current = path.read_text(encoding="utf-8") if path.exists() else None
    if current == content:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        backup = path.with_name(path.name + ".memory-hub.bak")
        shutil.copy2(path, backup)
    descriptor, temporary = tempfile.mkstemp(prefix=".%s." % path.name, dir=str(path.parent))
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, path.stat().st_mode & 0o777 if path.exists() else mode)
        os.replace(temporary, path)
    except Exception:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass
        raise
    return True


def install_json_hooks(path: Path, agent: str) -> bool:
    existing = load_json_object(path)
    rendered = render_json_hooks(existing, agent)
    return atomic_write(path, json.dumps(rendered, ensure_ascii=False, indent=2) + "\n")


def managed_handlers(data: Dict[str, Any]) -> List[Dict[str, Any]]:
    result = []
    hooks = data.get("hooks", {})
    if not isinstance(hooks, dict):
        raise InstallError("top-level hooks must be an object")
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            raise InstallError("hooks.%s must be an array" % event)
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                raise InstallError("hooks.%s[].hooks must be an array" % event)
            for handler in group["hooks"]:
                if is_managed_handler(handler):
                    result.append({"event": event, **handler})
    return result


def check_json_hooks(path: Path, agent: str) -> Dict[str, Any]:
    data = load_json_object(path)
    actual = managed_handlers(data)
    expected = desired_hooks(agent)
    errors = []
    by_event = {entry["event"]: entry for entry in actual}
    if len(actual) != len(expected):
        errors.append("expected %d managed hooks, found %d" % (len(expected), len(actual)))
    for event, handler in expected.items():
        found = by_event.get(event)
        if found is None:
            errors.append("missing %s" % event)
            continue
        comparable = {key: value for key, value in found.items() if key != "event"}
        if comparable != handler:
            errors.append("%s handler differs from the managed definition" % event)
    return {"ok": not errors, "path": str(path), "errors": errors, "hooks": len(actual)}


def relative_python_command(hooks_dir: Path, *args: str) -> str:
    """生成相对于 hooks.json 所在目录的可移植命令（Antigravity 执行 hook 时 cwd=hooks_dir）。"""
    direct_skill_hook = hooks_dir / "skills" / "memory-hub" / "scripts" / "memory_hook.py"
    rel_script: Optional[str] = None
    try:
        if direct_skill_hook.is_file() and direct_skill_hook.resolve() == MEMORY_HOOK.resolve():
            rel_script = "./skills/memory-hub/scripts/memory_hook.py"
    except OSError:
        rel_script = None
    if rel_script is None:
        try:
            rel_script = os.path.relpath(str(MEMORY_HOOK), str(hooks_dir)).replace("\\", "/")
        except ValueError:
            # Windows 跨盘符无法计算相对路径时安全回退本目录绝对路径
            return python_command(*args)
        if not rel_script.startswith((".", "/")):
            rel_script = "./" + rel_script
    py_exe = "python" if os.name == "nt" else "python3"
    parts = [py_exe, rel_script, *args]
    if os.name == "nt":
        return subprocess.list2cmdline(parts)
    return shlex.join(parts)


def desired_antigravity_hooks(
    hooks_path: Optional[Path] = None, relative: bool = False
) -> Dict[str, List[Dict[str, Any]]]:
    def build_cmd(*cmd_args: str) -> str:
        if relative and hooks_path is not None:
            return relative_python_command(hooks_path.parent, *cmd_args)
        return python_command(*cmd_args)

    return {
        "PreInvocation": [
            {
                "type": "command",
                "command": build_cmd("recall", "--source", "antigravity"),
                "timeout": 130,
            }
        ],
        "Stop": [
            {
                "type": "command",
                "command": build_cmd("capture", "--source", "antigravity"),
                "timeout": 120,
            }
        ],
    }


def is_legacy_antigravity_adapter_handler(handler: Any) -> bool:
    if not isinstance(handler, dict) or not isinstance(handler.get("command"), str):
        return False
    normalized = handler["command"].replace("\\", "/")
    return ANTIGRAVITY_LEGACY_ADAPTER_MARKER in normalized and (
        "memory-recall" in normalized or "memory-capture" in normalized
    )


def is_antigravity_memory_handler(handler: Any) -> bool:
    return is_managed_handler(handler) or is_legacy_antigravity_adapter_handler(handler)


def _clean_antigravity_group_handlers(group_obj: Dict[str, Any]) -> Dict[str, Any]:
    cleaned: Dict[str, Any] = {}
    for key, value in group_obj.items():
        if key == "enabled":
            cleaned[key] = value
            continue
        if not isinstance(value, list):
            cleaned[key] = value
            continue
        if key in ("PreToolUse", "PostToolUse"):
            kept_wrappers = []
            for wrapper in value:
                if not isinstance(wrapper, dict) or not isinstance(wrapper.get("hooks"), list):
                    kept_wrappers.append(wrapper)
                    continue
                kept = [h for h in wrapper["hooks"] if not is_antigravity_memory_handler(h)]
                if kept:
                    copied = dict(wrapper)
                    copied["hooks"] = kept
                    kept_wrappers.append(copied)
            if kept_wrappers:
                cleaned[key] = kept_wrappers
        else:
            kept_flat = [h for h in value if not is_antigravity_memory_handler(h)]
            if kept_flat:
                cleaned[key] = kept_flat
    return cleaned


def render_antigravity_hooks(
    existing: Dict[str, Any], hooks_path: Optional[Path] = None, relative: bool = False
) -> Dict[str, Any]:
    data = json.loads(json.dumps(existing))
    for group_name in list(data.keys()):
        group_val = data[group_name]
        if group_name == ANTIGRAVITY_MANAGED_GROUP:
            del data[group_name]
            continue
        if not isinstance(group_val, dict):
            continue
        cleaned_group = _clean_antigravity_group_handlers(group_val)
        event_keys = [k for k in cleaned_group.keys() if k != "enabled"]
        if event_keys:
            data[group_name] = cleaned_group
        else:
            del data[group_name]
    data[ANTIGRAVITY_MANAGED_GROUP] = desired_antigravity_hooks(
        hooks_path=hooks_path, relative=relative
    )
    return data


def install_antigravity_hooks(path: Path, relative: bool = False) -> bool:
    existing = load_json_object(path)
    rendered = render_antigravity_hooks(existing, hooks_path=path, relative=relative)
    return atomic_write(path, json.dumps(rendered, ensure_ascii=False, indent=2) + "\n")


def _antigravity_command_valid(
    command: str, expected_subcommand: str, hooks_dir: Path
) -> bool:
    try:
        tokens = shlex.split(command, posix=(os.name != "nt"))
    except ValueError:
        return False
    tokens = [tok.strip('"').strip("'") for tok in tokens]
    if expected_subcommand not in tokens:
        return False
    try:
        src_idx = tokens.index("--source")
    except ValueError:
        return False
    if src_idx + 1 >= len(tokens) or tokens[src_idx + 1] != "antigravity":
        return False
    script_tokens = [
        tok for tok in tokens if MANAGED_COMMAND_MARKER in tok.replace("\\", "/")
    ]
    if not script_tokens:
        return False
    script_path = Path(script_tokens[0]).expanduser()
    if not script_path.is_absolute():
        script_path = hooks_dir / script_path
    try:
        return script_path.is_file() and script_path.resolve() == MEMORY_HOOK.resolve()
    except OSError:
        return False


def check_antigravity_hooks(path: Path) -> Dict[str, Any]:
    data = load_json_object(path)
    errors: List[str] = []
    group = data.get(ANTIGRAVITY_MANAGED_GROUP)
    expected = desired_antigravity_hooks(hooks_path=path, relative=False)
    expected_rel = desired_antigravity_hooks(hooks_path=path, relative=True)
    hook_count = 0
    if not isinstance(group, dict):
        errors.append("missing %s hook group" % ANTIGRAVITY_MANAGED_GROUP)
    else:
        if group.get("enabled") is False:
            errors.append("%s hook group is disabled" % ANTIGRAVITY_MANAGED_GROUP)
        expected_subcommands = {"PreInvocation": "recall", "Stop": "capture"}
        min_timeouts = {"PreInvocation": 121, "Stop": 60}
        for event, subcmd in expected_subcommands.items():
            handlers = group.get(event)
            if not isinstance(handlers, list) or not handlers:
                errors.append("missing %s" % event)
                continue
            managed_in_event = [h for h in handlers if is_managed_handler(h)]
            hook_count += len(managed_in_event)
            if len(managed_in_event) != 1:
                errors.append(
                    "expected 1 managed handler in %s, found %d"
                    % (event, len(managed_in_event))
                )
                continue
            found = managed_in_event[0]
            if found in (expected[event][0], expected_rel[event][0]):
                continue
            cmd_ok = isinstance(found.get("command"), str) and _antigravity_command_valid(
                found["command"], subcmd, path.parent
            )
            timeout_val = found.get("timeout", 30)
            timeout_ok = isinstance(timeout_val, int) and timeout_val >= min_timeouts[event]
            type_ok = found.get("type", "command") == "command"
            if not (cmd_ok and timeout_ok and type_ok):
                errors.append("%s handler differs from the managed definition" % event)
    # 检查其他组是否残留旧 adapter.py 或重复的 memory_hook handler
    for other_name, other_val in data.items():
        if other_name == ANTIGRAVITY_MANAGED_GROUP or not isinstance(other_val, dict):
            continue
        if other_val.get("enabled") is False:
            continue
        for event_name, entries in other_val.items():
            if event_name == "enabled" or not isinstance(entries, list):
                continue
            flat_entries: List[Any] = []
            if event_name in ("PreToolUse", "PostToolUse"):
                for wrapper in entries:
                    if isinstance(wrapper, dict) and isinstance(wrapper.get("hooks"), list):
                        flat_entries.extend(wrapper["hooks"])
            else:
                flat_entries.extend(entries)
            for handler in flat_entries:
                if is_legacy_antigravity_adapter_handler(handler):
                    errors.append(
                        "legacy adapter handler still active in %s.%s; rerun install"
                        % (other_name, event_name)
                    )
                elif is_managed_handler(handler):
                    errors.append(
                        "duplicate memory-hub handler in %s.%s" % (other_name, event_name)
                    )
    return {"ok": not errors, "path": str(path), "errors": errors, "hooks": hook_count}


VERSION_PATTERN = re.compile(r'EXTENSION_VERSION\s*=\s*"([^"]+)"')


def pi_extension_version(content: str) -> str:
    match = VERSION_PATTERN.search(content)
    return match.group(1) if match else "unknown"


def render_pi_extension() -> str:
    template = PI_TEMPLATE.read_text(encoding="utf-8")
    return template.replace("__MEMORY_HOOK_JSON__", json.dumps(str(MEMORY_HOOK))).replace(
        "__PYTHON_JSON__", json.dumps(default_python())
    )


def install_pi_extension(path: Path) -> bool:
    return atomic_write(path, render_pi_extension(), mode=0o600)


def check_pi_extension(path: Path) -> Dict[str, Any]:
    errors = []
    managed = render_pi_extension()
    managed_version = pi_extension_version(managed)
    installed_version = None
    if not path.is_file():
        errors.append("extension file is missing")
    else:
        content = path.read_text(encoding="utf-8")
        installed_version = pi_extension_version(content)
        if installed_version != managed_version:
            errors.append(
                "extension version %s is outdated (managed %s); rerun install"
                % (installed_version, managed_version)
            )
        elif content != managed:
            errors.append("extension differs from the managed definition")
        if "--flush-limit" in content:
            errors.append("agent_end must upload instead of deferring the flush")
        for event in ("before_agent_start", "agent_end", "session_shutdown"):
            if 'pi.on("%s"' % event not in content:
                errors.append("missing %s handler" % event)
        # v5 契约：agent_end 立即 enqueue-only（write-ahead marker 先落盘，
        # capture --no-flush --json），flush 才走 AFK 防抖（空闲计时、新 prompt
        # 取消、计时器不拖住退出）；session_start catch-up 补传遗留 marker。
        for marker in (
            "pi-pending-enqueues",
            "writeMarker",
            '"--no-flush"',
            "setTimeout",
            ".unref()",
            "MEMORY_HOOK_PI_CAPTURE_DELAY_MS",
            "cancelPendingFlush",
            "catchupPending",
            "project_bootstrap",
            "MEMORY_HOOK_PI_BOOTSTRAP_TIMEOUT_MS",
        ):
            if marker not in content:
                errors.append(
                    "pi durable-enqueue/idle-debounced-flush contract broken: missing %s"
                    % marker
                )
        # persona-card 工具独立于首轮 opt-in；保留长度上限与失败 trace。
        for marker in (
            'name: "memory_persona_card"',
            "MEMORY_HOOK_PI_PERSONA_CARD",
            "personaCardMaxChars = 2500",
            'trace("memory_persona_card"',
        ):
            if marker not in content:
                errors.append(
                    "pi persona-card contract broken: missing %s" % marker
                )
    return {
        "ok": not errors,
        "path": str(path),
        "errors": errors,
        "version": installed_version,
        "managed_version": managed_version,
    }


class CodexAppServer:
    def __init__(self, executable: str, codex_home: Path):
        env = os.environ.copy()
        env["CODEX_HOME"] = str(codex_home)
        self.process = subprocess.Popen(
            [executable, "app-server", "--listen", "stdio://"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            env=env,
        )
        if self.process.stdin is None or self.process.stdout is None:
            raise InstallError("failed to open Codex app-server pipes")
        # selectors/select() does not work on anonymous pipes on Windows;
        # use a reader thread + queue which is portable.
        self.lines: "queue.Queue[str]" = queue.Queue()
        self.reader = threading.Thread(
            target=self._read_lines, args=(self.process.stdout, self.lines), daemon=True
        )
        self.reader.start()
        self.next_id = 1
        self.request(
            "initialize",
            {
                "clientInfo": {"name": "memory-hub-hook-installer", "version": "1"},
                "capabilities": {"experimentalApi": True},
            },
        )
        self._send({"method": "initialized"})

    @staticmethod
    def _read_lines(stream: Any, out: "queue.Queue[str]") -> None:
        try:
            for line in stream:
                out.put(line)
        except Exception:
            pass
        out.put("")

    def _send(self, message: Dict[str, Any]) -> None:
        assert self.process.stdin is not None
        self.process.stdin.write(json.dumps(message, separators=(",", ":")) + "\n")
        self.process.stdin.flush()

    def request(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        request_id = self.next_id
        self.next_id += 1
        self._send({"id": request_id, "method": method, "params": params})
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                line = self.lines.get(timeout=max(0.05, deadline - time.monotonic()))
            except queue.Empty:
                break
            if not line:
                break
            try:
                response = json.loads(line)
            except json.JSONDecodeError:
                continue
            if response.get("id") != request_id:
                continue
            if "error" in response:
                raise InstallError("Codex %s failed: %s" % (method, response["error"]))
            result = response.get("result")
            if not isinstance(result, dict):
                raise InstallError("Codex %s returned an invalid response" % method)
            return result
        raise InstallError("Codex %s timed out" % method)

    def close(self) -> None:
        if self.process.stdin is not None and not self.process.stdin.closed:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            self.process.wait(timeout=5)

    def __enter__(self) -> "CodexAppServer":
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()


def codex_memory_hooks(result: Dict[str, Any], hooks_path: Path) -> List[Dict[str, Any]]:
    entries = result.get("data")
    if not isinstance(entries, list) or not entries:
        raise InstallError("Codex hooks/list returned no entries")
    errors = []
    warnings = []
    hooks = []
    expected_path = str(hooks_path.resolve())
    for entry in entries:
        errors.extend(entry.get("errors") or [])
        warnings.extend(entry.get("warnings") or [])
        for hook in entry.get("hooks") or []:
            if hook.get("sourcePath") == expected_path and MANAGED_COMMAND_MARKER in str(
                hook.get("command") or ""
            ).replace("\\", "/"):
                hooks.append(hook)
    if errors:
        raise InstallError("Codex hook errors: %s" % json.dumps(errors, ensure_ascii=False))
    relevant_warnings = [warning for warning in warnings if "memory_hook" in warning]
    if relevant_warnings:
        raise InstallError("Codex hook warnings: %s" % "; ".join(relevant_warnings))
    return hooks


def quoted_key_segment(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def verify_or_trust_codex(
    codex_home: Path,
    cwd: Path,
    executable: str,
    apply_trust: bool,
) -> Dict[str, Any]:
    hooks_path = codex_home / "hooks.json"
    config_path = codex_home / "config.toml"
    with CodexAppServer(executable, codex_home) as server:
        listed = server.request("hooks/list", {"cwds": [str(cwd.resolve())]})
        hooks = codex_memory_hooks(listed, hooks_path)
        if len(hooks) != 3:
            raise InstallError("Codex expected 3 Memory Hub hooks, found %d" % len(hooks))
        events = {hook.get("eventName") for hook in hooks}
        expected_events = {"stop", "sessionEnd", "userPromptSubmit"}
        if events != expected_events:
            raise InstallError("Codex Memory Hub event set is incomplete: %s" % sorted(events))
        pending = [hook for hook in hooks if hook.get("trustStatus") != "trusted"]
        if pending and apply_trust:
            edits = []
            for hook in pending:
                key = str(hook["key"])
                current_hash = hook.get("currentHash")
                if not isinstance(current_hash, str) or not current_hash.startswith("sha256:"):
                    raise InstallError("Codex returned an invalid hook hash for %s" % key)
                edits.append(
                    {
                        "keyPath": 'hooks.state."%s".trusted_hash'
                        % quoted_key_segment(key),
                        "value": current_hash,
                        "mergeStrategy": "upsert",
                    }
                )
            server.request(
                "config/batchWrite",
                {
                    "filePath": str(config_path),
                    "reloadUserConfig": True,
                    "edits": edits,
                },
            )
            listed = server.request("hooks/list", {"cwds": [str(cwd.resolve())]})
            hooks = codex_memory_hooks(listed, hooks_path)
        statuses = {hook.get("trustStatus") for hook in hooks}
        if statuses != {"trusted"}:
            raise InstallError("Codex Memory Hub hooks are not all trusted: %s" % sorted(statuses))
        return {"ok": True, "trusted": len(hooks), "path": str(hooks_path)}


def alias_state_dir(home: Path) -> Path:
    override = os.environ.get("MEMORY_HOOK_STATE_DIR")
    if override:
        return Path(override).expanduser()
    return home / ".local" / "state" / "memory-hub-hook"


def _alias_version(data: Any) -> str:
    return str(data.get("version") or "") if isinstance(data, dict) else ""


def install_project_aliases(home: Path) -> Dict[str, Any]:
    """把 assets/project-aliases.json 部署到 hook state dir。

    memory_hook.py（三端 hook capture）与 upload_sessions.py（批量归档）都读
    这份本地副本，保证 project 归并口径一致。atomic_write 自带 .memory-hub.bak
    备份与 unchanged 短路。
    """
    target = alias_state_dir(home) / ALIAS_FILENAME
    try:
        content = ALIAS_TEMPLATE.read_text(encoding="utf-8")
        data = json.loads(content)
    except (OSError, json.JSONDecodeError) as error:
        raise InstallError("alias template unreadable: %s" % error)
    if not isinstance(data, dict) or not isinstance(data.get("aliases"), dict):
        raise InstallError("alias template has no 'aliases' object")
    changed = atomic_write(target, content if content.endswith("\n") else content + "\n")
    return {
        "ok": True,
        "changed": changed,
        "path": str(target),
        "version": _alias_version(data),
    }


def check_project_aliases(home: Path) -> Dict[str, Any]:
    target = alias_state_dir(home) / ALIAS_FILENAME
    try:
        template_data = json.loads(ALIAS_TEMPLATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return {"ok": False, "errors": ["alias template unreadable: %s" % error]}
    template_version = _alias_version(template_data)
    if not target.exists():
        return {
            "ok": False,
            "errors": ["project aliases not installed; rerun install"],
            "path": str(target),
        }
    try:
        installed_data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return {"ok": False, "errors": ["project aliases unreadable: %s" % error]}
    installed_version = _alias_version(installed_data)
    if template_version and installed_version != template_version:
        return {
            "ok": False,
            "errors": [
                "project aliases version %s is outdated (managed %s); rerun install"
                % (installed_version or "<none>", template_version)
            ],
            "path": str(target),
        }
    return {
        "ok": True,
        "errors": [],
        "path": str(target),
        "version": installed_version,
    }


def normalize_project(value: str) -> str:
    normalized = PROJECT_ID_RE.sub("-", value.strip().lower()).strip("-._:")
    if not normalized or not normalized[0].isalnum():
        return ""
    return normalized[:128]


def machine_project_path(home: Path) -> Path:
    return alias_state_dir(home) / PROJECT_FILENAME


def load_local_aliases(home: Path) -> Dict[str, str]:
    """读取本机级 project 别名（project-aliases.local.json 的 aliases 映射）。

    本机级映射不进 git、不随 skill 模板扩散；支持 "*" catch-all。
    """
    path = machine_project_path(home)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    raw = data.get("aliases") if isinstance(data, dict) else None
    if not isinstance(raw, dict):
        return {}
    aliases: Dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        dst = normalize_project(value)
        if not dst:
            continue
        if key.strip() == "*":
            aliases["*"] = dst
            continue
        src = normalize_project(key)
        if src:
            aliases[src] = dst
    return aliases


def load_machine_project(home: Path) -> Optional[str]:
    """本机 catch-all project（local 别名的 "*" 条目，如 {"*": "nas"}）。"""
    return load_local_aliases(home).get("*")


def suggest_project() -> str:
    """新机器的 project 建议：优先主机名（机器身份），其次 cwd 末级目录名。"""
    host = normalize_project(socket.gethostname())
    if host:
        return host
    cwd_name = normalize_project(Path.cwd().name)
    return cwd_name or "agent-history"


def resolve_machine_project(
    args: argparse.Namespace, home: Path
) -> Tuple[Optional[str], Dict[str, str]]:
    """决定本机 project：只允许显式 --project 新建或修改 catch-all。

    已有 catch-all 仅报告、不重写；未设置时只回传建议。安装器不能根据主机名或
    空的交互输入猜测 project，否则多 workspace 工作站会被错误合并到一个 scope。
    """
    if args.project:
        project_id = normalize_project(args.project)
        if not project_id:
            raise InstallError("invalid --project %r" % args.project)
        return project_id, {"source": "flag"}
    existing = load_machine_project(home)
    if existing:
        return existing, {"source": "existing"}
    return None, {"source": "none", "suggestion": suggest_project()}


def install_machine_project(
    project_id: str, home: Path, meta: Dict[str, str]
) -> Dict[str, Any]:
    target = machine_project_path(home)
    # 本机映射是字典：--project <id> 写入 catch-all "*" 条目，保留已有具体条目。
    aliases = load_local_aliases(home)
    aliases["*"] = project_id
    data = {
        "aliases": aliases,
        "source": meta.get("source"),
        "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    content = json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    changed = atomic_write(target, content)
    return {
        "ok": True,
        "changed": changed,
        "path": str(target),
        "set": True,
        "project_id": project_id,
        "aliases": aliases,
    }


def check_machine_project(home: Path) -> Dict[str, Any]:
    aliases = load_local_aliases(home)
    path = str(machine_project_path(home))
    if aliases:
        return {
            "ok": True,
            "set": True,
            "aliases": aliases,
            "project_id": aliases.get("*"),
            "path": path,
        }
    return {
        "ok": True,
        "set": False,
        "suggestion": suggest_project(),
        "path": path,
    }


def apply_machine_project(args: argparse.Namespace, home: Path) -> Dict[str, Any]:
    """显式 --project 才写入；普通 install 只报告现有 local 映射。"""
    project_id, project_meta = resolve_machine_project(args, home)
    if project_id and project_meta.get("source") == "flag":
        return install_machine_project(project_id, home, project_meta)

    status = {**check_machine_project(home), "changed": False}
    if not status.get("set"):
        status["suggestion"] = project_meta.get("suggestion") or suggest_project()
        status["hint"] = "set this machine's project with --project <id>"
    return status


def resolve_hub_url(home: Path) -> str:
    return (
        os.environ.get("MEMORY_HUB_URL")
        or _read_persisted_env_var(home, "MEMORY_HUB_URL")
        or DEFAULT_HUB_URL
    ).rstrip("/")


def health_check(home: Optional[Path] = None) -> Dict[str, Any]:
    url = resolve_hub_url(home or Path.home())
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url + "/health/ready", timeout=5) as response:
            result = json.loads(response.read())
        ready = (
            result.get("status") == "ready"
            and result.get("dependencies", {}).get("graphiti") is True
            and result.get("dependencies", {}).get("metadata") is True
            and result.get("write_degraded") is False
        )
        return {"ok": ready, "url": url, "response": result}
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as error:
        return {"ok": False, "url": url, "error": str(error)}


def resolve_identity(args: argparse.Namespace) -> Dict[str, str]:
    """install 必须确定用户身份：优先命令行，其次已有环境变量。"""
    user_id = (
        args.user_id
        or os.environ.get("MEMORY_HUB_CLIENT_USER_ID")
        or os.environ.get("MEMORY_HUB_USER_ID")
        or ""
    ).strip()
    if not user_id:
        raise InstallError(
            "install requires --user-id (or a preset MEMORY_HUB_CLIENT_USER_ID)"
        )
    return {"MEMORY_HUB_CLIENT_USER_ID": user_id}


def persist_env_windows(values: Dict[str, str]) -> bool:
    """写入 HKCU\\Environment（用户级）并广播 WM_SETTINGCHANGE。返回是否有变化。"""
    import winreg

    changed = False
    with winreg.OpenKey(
        winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE
    ) as key:
        for name, value in values.items():
            try:
                current, _ = winreg.QueryValueEx(key, name)
            except FileNotFoundError:
                current = None
            if current != value:
                winreg.SetValueEx(key, name, 0, winreg.REG_SZ, value)
                changed = True
    if changed:
        try:
            import ctypes

            ctypes.windll.user32.SendMessageTimeoutW(
                0xFFFF,  # HWND_BROADCAST
                0x001A,  # WM_SETTINGCHANGE
                0,
                "Environment",
                0x0002,  # SMTO_ABORTIFHUNG
                5000,
                ctypes.byref(ctypes.c_ulong()),
            )
        except Exception:
            pass  # 广播失败不影响注册表持久化结果
    return changed


def persist_env_posix(values: Dict[str, str], home: Path) -> List[str]:
    """以标记块写入 ~/.profile（macOS 同时写 ~/.zprofile），返回涉及的文件。"""
    block_lines = [PROFILE_BLOCK_BEGIN]
    for name, value in values.items():
        block_lines.append("export %s=%s" % (name, shlex.quote(value)))
    block_lines.append(PROFILE_BLOCK_END)
    block = "\n".join(block_lines)
    pattern = re.compile(
        re.escape(PROFILE_BLOCK_BEGIN) + ".*?" + re.escape(PROFILE_BLOCK_END), re.DOTALL
    )
    targets = [home / ".profile"]
    if sys.platform == "darwin":
        targets.append(home / ".zprofile")
    # Bash 登录环境若存在 ~/.bash_profile 且不 source ~/.profile，只写 .profile 永远不生效；
    # 已存在就纳入 targets（含块则更新、无块则追加），不新建 rc 文件
    bash_profile = home / ".bash_profile"
    if bash_profile.exists() and bash_profile not in targets:
        targets.append(bash_profile)
    contains_secret = "MEMORY_HUB_API_KEY" in values
    written = []
    for target in targets:
        content = target.read_text(encoding="utf-8") if target.exists() else ""
        if pattern.search(content):
            updated = pattern.sub(block, content)
        elif content.strip():
            updated = content.rstrip("\n") + "\n\n" + block + "\n"
        else:
            updated = block + "\n"
        if updated != content:
            # 含 bearer token 时先收紧既有文件权限再写入，消除 0644 暴露窗口
            if contains_secret and target.exists():
                os.chmod(target, 0o600)
            target.write_text(updated, encoding="utf-8")
        # 标记块含 bearer token 时强制 0600（新建文件靠 umask，这里兜底），避免本机其他账号读取
        if contains_secret:
            os.chmod(target, 0o600)
        written.append(str(target))
    return written


def persist_identity(values: Dict[str, str], home: Path) -> Dict[str, Any]:
    """把身份三项持久化到用户级环境变量，全局进程默认读取。"""
    for name, value in values.items():
        os.environ[name] = value
    if os.name == "nt":
        changed = persist_env_windows(values)
        return {
            "user_id": values["MEMORY_HUB_CLIENT_USER_ID"],
            "backend": "registry:HKCU\\Environment",
            "changed": changed,
            "vars": sorted(values),
        }
    files = persist_env_posix(values, home)
    return {
        "user_id": values["MEMORY_HUB_CLIENT_USER_ID"],
        "backend": "shell-profile",
        "files": files,
        "vars": sorted(values),
    }


def identity_status() -> Dict[str, Any]:
    """check 用的只读身份状态。"""
    user_id = os.environ.get("MEMORY_HUB_CLIENT_USER_ID") or os.environ.get(
        "MEMORY_HUB_USER_ID"
    )
    return {
        "user_id": user_id,
        "source": "environment" if user_id else "missing",
    }


def _read_persisted_env_var(home: Path, name: str) -> Optional[str]:
    """从用户级持久化位置读环境变量（POSIX: ~/.profile / ~/.zprofile；Windows: 注册表）。

    check 只读进程环境变量会漏掉「已持久化但本进程未加载」的情况
    （与 identity 的 source=missing 同一坑），所以回退解析持久化位置。
    """
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, "Environment", 0, winreg.KEY_QUERY_VALUE
            ) as key:
                value, _ = winreg.QueryValueEx(key, name)
            return str(value) if value else None
        except (OSError, FileNotFoundError):
            return None
    export_pattern = re.compile(
        r"^\s*export\s+" + re.escape(name) + r"\s*=\s*(.+?)\s*$", re.MULTILINE
    )
    block_pattern = re.compile(
        re.escape(PROFILE_BLOCK_BEGIN) + "(.*?)" + re.escape(PROFILE_BLOCK_END), re.DOTALL
    )

    def unquote(raw: str) -> str:
        try:
            return shlex.split(raw)[0]
        except (ValueError, IndexError):
            return raw.strip("'\"")

    filenames = (".profile", ".zprofile", ".bash_profile")
    # 第一优先：托管标记块内的赋值。install 把同一块同步写进所有 targets，块间天然一致，
    # 按 targets 顺序取首个含块文件即可（避免跨 shell 启动文件「最后赋值」语义随 shell 而异）
    for filename in filenames:
        try:
            content = (home / filename).read_text(encoding="utf-8")
        except OSError:
            continue
        blocks = block_pattern.findall(content)
        if not blocks:
            continue
        for match in export_pattern.finditer(blocks[-1]):
            return unquote(match.group(1))
    # 兜底：块外手工 export，同一文件内取最后一次赋值，文件间按优先级顺序取首个命中
    for filename in filenames:
        try:
            content = (home / filename).read_text(encoding="utf-8")
        except OSError:
            continue
        value: Optional[str] = None
        for match in export_pattern.finditer(content):
            value = unquote(match.group(1))
        if value is not None:
            return value
    return None


# 与 memory_hook.load_team_current_member 的 normalize_identifier 判定对齐：
# 含非法字符或超长即拒绝并回退 client-profile，不拿未清洗的值去探测
TEAM_USER_ID_RE = re.compile(r"^[A-Za-z0-9._:\-]{1,128}$")


def _team_user_id(cwd: Path) -> Optional[str]:
    """从 cwd 向上查找最近的 .team/settings.local.json，读 currentMember。

    与 memory_hook 的用户解析优先级一致：env 之后、client-profile.json 之前。
    """
    current = cwd.resolve()
    while True:
        candidate = current / ".team" / "settings.local.json"
        try:
            data = json.loads(candidate.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            data = None
        if isinstance(data, dict):
            current_member = data.get("currentMember")
            if isinstance(current_member, str):
                member = current_member.strip()
                if TEAM_USER_ID_RE.match(member):
                    return member
        if current.parent == current:
            return None
        current = current.parent


def _check_user_id(home: Path, cwd: Path) -> str:
    """check 探测用的用户身份：环境 → 持久化 profile → .team → client-profile.json。

    生产模式下 Hub 按 token 绑定账号 + scope 授权；用占位用户探测会被 403
    误判为 token 无效，所以必须按 hook 同一优先级解析真实用户。
    """
    user_id = os.environ.get("MEMORY_HUB_CLIENT_USER_ID") or os.environ.get(
        "MEMORY_HUB_USER_ID"
    )
    if user_id:
        return user_id
    persisted = _read_persisted_env_var(home, "MEMORY_HUB_CLIENT_USER_ID")
    if persisted:
        return persisted
    team = _team_user_id(cwd)
    if team:
        return team
    try:
        profile = json.loads(
            (alias_state_dir(home) / "client-profile.json").read_text(encoding="utf-8")
        )
        user_id = profile.get("user_id")
        if isinstance(user_id, str) and user_id:
            return user_id
    except (OSError, json.JSONDecodeError):
        pass
    return "memory-hub-check"


def _hub_probe(
    hub_url: str, path: str, api_key: Optional[str], user_id: str
) -> Tuple[Optional[int], Optional[str]]:
    """GET <hub><path>，返回 (HTTP status, error)。网络层失败时 status 为 None。"""
    url = hub_url.rstrip("/")
    headers = {
        "X-Agent-Id": os.environ.get("MEMORY_HUB_AGENT_ID", "memory-hub-install-hooks"),
        "X-Project-Id": "memory-hub",
        "X-User-Id": user_id,
    }
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    request = urllib.request.Request(url + path, headers=headers)
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=5) as response:
            return response.status, None
    except urllib.error.HTTPError as error:
        return error.code, None
    except (OSError, urllib.error.URLError) as error:
        return None, str(error)


def auth_status(home: Path, cwd: Path) -> Dict[str, Any]:
    """check 用：MEMORY_HUB_API_KEY 是否设置且被服务端接受。

    服务端 ENVIRONMENT 非 development/test 时数据面强制认证（mhu_ agent token）；
    key 缺失时 hook capture 仍会落本地 spool（不丢数据），但上传全部 401 积压。
    开发模式下匿名可访问，但已配置的过期 key 同样会让 hook 请求 401（dev 自报仅在
    无 Authorization 头时生效），所以只要配了 key 就实测验证。
    """
    env_key = os.environ.get("MEMORY_HUB_API_KEY")
    persisted_key = None if env_key else _read_persisted_env_var(home, "MEMORY_HUB_API_KEY")
    key = env_key or persisted_key
    source = "environment" if env_key else ("profile" if persisted_key else "missing")
    user_id = _check_user_id(home, cwd)
    # Hub 地址同样可能是持久化在 profile 里的（进程未加载新 profile 时 env 缺失）
    hub_url = resolve_hub_url(home)
    anonymous_status, probe_error = _hub_probe(hub_url, "/v1/projects", None, user_id)
    if anonymous_status is None:
        warnings = [
            "Memory Hub unreachable (%s); cannot verify the auth requirement" % probe_error
        ]
        if not env_key:
            warnings.append("MEMORY_HUB_API_KEY is not set in this process")
        return {
            "ok": True,
            "required": None,
            "token_source": source,
            "warnings": warnings,
        }
    required: Optional[bool]
    if anonymous_status == 401:
        required = True
    elif 200 <= anonymous_status < 300:
        required = False
    else:
        # 403/404/429/5xx 等都不能证明「不需要认证」（可能是代理/服务暂时异常），按未知处理
        required = None
    if not key:
        if required is False:
            return {
                "ok": True,
                "required": False,
                "token_source": source,
                "note": "server does not require auth (development/test mode)",
            }
        if required is None:
            return {
                "ok": True,
                "required": None,
                "token_source": source,
                "warnings": [
                    "anonymous probe returned HTTP %s; cannot confirm whether auth is required, "
                    "and MEMORY_HUB_API_KEY is not set — if the server is in production mode "
                    "every upload will fail with HTTP 401" % anonymous_status
                ],
            }
        if os.name == "nt":
            remedy = (
                "persist it for the current user in PowerShell: "
                "[Environment]::SetEnvironmentVariable('MEMORY_HUB_API_KEY', '<token>', 'User')"
            )
        else:
            remedy = (
                "append 'export MEMORY_HUB_API_KEY=<token>' to ~/.profile "
                "(and ~/.zprofile on macOS)"
            )
        return {
            "ok": False,
            "required": True,
            "token_source": "missing",
            "errors": [
                "MEMORY_HUB_API_KEY is not set, but the server requires authentication; "
                "captures still queue locally but every upload fails with HTTP 401. "
                "Generate an agent token (mhu_...) from the dashboard "
                "(https://luckeyhome.site/memory-hub/), then " + remedy + ", "
                "restart the agents and run memory_hook.py flush"
            ],
        }
    authed_status, auth_error = _hub_probe(hub_url, "/v1/projects", key, user_id)
    if authed_status == 200:
        result: Dict[str, Any] = {
            "ok": True,
            "required": required,
            "token_source": source,
            "token_accepted": True,
        }
        if source == "profile":
            result["warnings"] = [
                "token is persisted in the shell profile but missing from this process env; "
                "restart running agents so their hooks pick it up"
            ]
        return result
    if authed_status == 401:
        note = "" if required is not False else (
            " (the server allows anonymous access, but hooks always send the configured "
            "Authorization header, and an invalid token is rejected before dev fallback)"
        )
        return {
            "ok": False,
            "required": required,
            "token_source": source,
            "token_accepted": False,
            "errors": [
                "MEMORY_HUB_API_KEY (source: %s) was rejected by the server (HTTP 401)%s; "
                "regenerate an agent token from the dashboard and update the persisted value"
                % (source, note)
            ],
        }
    if authed_status == 403:
        return {
            "ok": False,
            "required": required,
            "token_source": source,
            "token_accepted": False,
            "errors": [
                "MEMORY_HUB_API_KEY authenticated but the server forbids user '%s' (HTTP 403); "
                "the token is likely bound to a different account — regenerate it for this user"
                % user_id
            ],
        }
    # 429/5xx 等暂时性错误不能判定 token 失效，降级为 warning
    return {
        "ok": True,
        "required": required,
        "token_source": source,
        "warnings": [
            "could not verify the token (status=%s, error=%s); treating as unverifiable"
            % (authed_status, auth_error)
        ],
    }


def codex_home(home: Path) -> Path:
    """Codex 的配置根：CODEX_HOME 优先（Orca 等宿主会把 codex 运行时重定向到
    自己的 home，如 orca/codex-runtime-home/home；此时 ~/.codex 下的 hooks.json
    根本不是运行时会读的副本——2026-09-01 实例：修复只写 ~/.codex，Orca 拉起的
    codex 仍读旧配置，hook 持续 spawn 失败）。
    """
    override = os.environ.get("CODEX_HOME")
    if override and override.strip():
        return Path(override).expanduser()
    return home / ".codex"


def antigravity_detected(home: Path) -> bool:
    gemini = home / ".gemini"
    for variant in ("antigravity", "antigravity-cli", "antigravity-ide"):
        if (gemini / variant).exists():
            return True
    if (gemini / "config" / "hooks.json").exists():
        return True
    return bool(shutil.which("agy"))


def parse_agents(value: str, home: Path) -> List[str]:
    supported = ("claude", "codex", "pi", "antigravity")
    if value == "all":
        return list(supported)
    if value == "auto":
        detectors = {
            "claude": lambda: (home / ".claude").exists() or bool(shutil.which("claude")),
            "codex": lambda: codex_home(home).exists() or bool(shutil.which("codex")),
            "pi": lambda: (home / ".pi" / "agent").exists() or bool(shutil.which("pi")),
            "antigravity": lambda: antigravity_detected(home),
        }
        detected = [agent for agent in supported if detectors[agent]()]
        if not detected:
            raise InstallError("no supported agent was detected; use --agents all")
        return detected
    requested = [item.strip().lower() for item in value.split(",") if item.strip()]
    invalid = sorted(set(requested) - set(supported))
    if invalid:
        raise InstallError("unsupported agents: %s" % ", ".join(invalid))
    return list(dict.fromkeys(requested))


def agent_paths(
    home: Path, antigravity_hooks_path: Optional[Path] = None
) -> Dict[str, Path]:
    return {
        "claude": home / ".claude" / "settings.json",
        "codex": codex_home(home) / "hooks.json",
        "pi": home / ".pi" / "agent" / "extensions" / "memory-hub.ts",
        "antigravity": (
            antigravity_hooks_path.expanduser()
            if antigravity_hooks_path is not None
            else home / ".gemini" / "config" / "hooks.json"
        ),
    }


def run(
    action: str,
    agents: Iterable[str],
    home: Path,
    codex_bin: str,
    cwd: Path,
    relative: bool = False,
    antigravity_hooks_path: Optional[Path] = None,
) -> Dict[str, Any]:
    paths = agent_paths(home, antigravity_hooks_path=antigravity_hooks_path)
    results: Dict[str, Any] = {}
    for agent in agents:
        try:
            if action == "install":
                if agent in ("claude", "codex"):
                    changed = install_json_hooks(paths[agent], agent)
                elif agent == "antigravity":
                    changed = install_antigravity_hooks(paths[agent], relative=relative)
                else:
                    changed = install_pi_extension(paths[agent])
            else:
                changed = False
            if agent in ("claude", "codex"):
                check = check_json_hooks(paths[agent], agent)
            elif agent == "antigravity":
                check = check_antigravity_hooks(paths[agent])
            else:
                check = check_pi_extension(paths[agent])
            if not check["ok"]:
                raise InstallError("; ".join(check["errors"]))
            if agent == "codex":
                cx_home = codex_home(home)
                config_path = cx_home / "config.toml"
                if action == "install" and not config_path.exists():
                    atomic_write(config_path, "")
                trust = verify_or_trust_codex(
                    cx_home, cwd, codex_bin, apply_trust=action == "install"
                )
                check.update(trust)
            results[agent] = {"ok": True, "changed": changed, **check}
        except (InstallError, OSError, UnicodeError, subprocess.SubprocessError) as error:
            results[agent] = {"ok": False, "error": str(error), "path": str(paths[agent])}
    return {"ok": all(value.get("ok") for value in results.values()), "agents": results}


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="memory-hub-install-hooks")
    parser.add_argument("action", choices=("install", "check"))
    parser.add_argument("--agents", default="auto", help="auto, all, or comma-separated agents")
    parser.add_argument("--home", type=Path, default=Path.home())
    parser.add_argument("--codex-bin", default=shutil.which("codex") or "codex")
    parser.add_argument("--cwd", type=Path, default=Path.cwd())
    parser.add_argument(
        "--user-id",
        default=None,
        help="Memory Hub user id; install 时必填，持久化到用户环境变量 MEMORY_HUB_CLIENT_USER_ID",
    )
    parser.add_argument(
        "--project",
        default=None,
        help="本机级 project（机器级字典映射，写入 state dir 的 project-aliases.local.json，"
        "如 --project nas 写为 {\"*\":\"nas\"} catch-all）；"
        "只有显式提供本参数才会新建或修改 catch-all；普通 install 只保留现有配置",
    )
    parser.add_argument(
        "--relative",
        action="store_true",
        help="Antigravity hooks.json 使用相对于 hooks.json 所在目录的相对脚本路径（适合跨机器同步或工作区 .agent/hooks.json）",
    )
    parser.add_argument(
        "--antigravity-hooks-path",
        type=Path,
        default=None,
        help="覆盖 Antigravity hooks.json 目标路径（默认 ~/.gemini/config/hooks.json，可指定工作区 .agent/hooks.json）",
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        agents = parse_agents(args.agents, args.home)
        result = run(
            args.action,
            agents,
            args.home,
            args.codex_bin,
            args.cwd,
            relative=args.relative,
            antigravity_hooks_path=args.antigravity_hooks_path,
        )
        if args.action == "install":
            identity = resolve_identity(args)
            # API key 一并持久化：进程环境 > 沿用 profile/注册表已有 > 交互式隐藏输入。
            # 不提供 --api-key argv 参数（会留 shell history 与进程列表）；
            # persist_env_* 整体重建标记块，不携带会在升级重装时静默抹掉 key。
            api_key = os.environ.get("MEMORY_HUB_API_KEY") or _read_persisted_env_var(
                args.home, "MEMORY_HUB_API_KEY"
            )
            if not api_key and sys.stdin.isatty():
                import getpass

                try:
                    entered = getpass.getpass(
                        "Memory Hub agent token (mhu_..., empty to skip): "
                    )
                except (EOFError, OSError):
                    entered = ""
                api_key = entered.strip() or None
            if api_key:
                identity["MEMORY_HUB_API_KEY"] = api_key
            # 重建托管标记块时保留 URL，避免升级安装静默丢失用户入口配置。
            identity["MEMORY_HUB_URL"] = resolve_hub_url(args.home)
            result["identity"] = persist_identity(identity, args.home)
            result["project_aliases"] = install_project_aliases(args.home)
            result["project"] = apply_machine_project(args, args.home)
        else:
            result["identity"] = identity_status()
            result["project_aliases"] = check_project_aliases(args.home)
            result["project"] = check_machine_project(args.home)
            result["auth"] = auth_status(args.home, args.cwd)
        if not result["project_aliases"].get("ok"):
            result["ok"] = False
        if not result.get("auth", {}).get("ok", True):
            result["ok"] = False
        result["service"] = health_check(args.home)
        print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        return 0 if result["ok"] else 1
    except InstallError as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
