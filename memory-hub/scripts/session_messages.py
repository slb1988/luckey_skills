"""Shared transcript message extraction for Memory Hub hook utilities.

The Codex Desktop rollout format has changed more than once and can persist
the same visible message through multiple event families.  Transcript-level
selection is therefore as important as record-level parsing: choosing one
canonical Codex family prevents duplicate messages and excludes the injected
developer/context records carried by ``response_item``.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import sqlite3
import urllib.parse
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple


TEXT_BLOCK_TYPES = {"text", "input_text", "output_text"}
INJECTED_USER_PREFIXES = (
    "<recommended_plugins>",
    "<environment_context>",
    "<app-context>",
    "<skills_instructions>",
    "<permissions instructions>",
    "<user_action>",
    "<turn_aborted>",
    "<user_instructions>",
    "<skill>",
    "<collaboration_mode>",
    "# agents.md instructions",
    "the following is the codex agent history",
    "warning: apply_patch was requested via exec_command.",
)
SYNTHETIC_ASSISTANT_PREFIXES = (
    "**handoff summary**",
    "## current request",
    "# current request",
)
ATTACHMENT_WRAPPER_RE = re.compile(r"<image(?:\s[^>]*)?>.*?</image>", re.IGNORECASE | re.DOTALL)
ANTIGRAVITY_VARIANTS = ("antigravity", "antigravity-cli", "antigravity-ide")
ANTIGRAVITY_UUID_RE = re.compile(
    r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$",
    re.IGNORECASE,
)


def strip_antigravity_user_request(text: str) -> str:
    """剥掉 Antigravity 包在用户输入外的 <USER_REQUEST>/<ADDITIONAL_METADATA> 封套。"""
    if not isinstance(text, str) or "<USER_REQUEST>" not in text:
        return text
    start = text.find("<USER_REQUEST>")
    end = text.find("</USER_REQUEST>", start + len("<USER_REQUEST>"))
    if start != -1 and end > start:
        return text[start + len("<USER_REQUEST>"):end].strip()
    return text


def unwrap_antigravity_arg(value: Any) -> Any:
    """兼容紧凑版 transcript.jsonl 将 args 字符串值二次 JSON 编码的情况。"""
    if isinstance(value, str) and len(value) >= 2 and value[0] == '"' and value[-1] == '"':
        try:
            parsed = json.loads(value)
        except ValueError:
            return value
        if isinstance(parsed, str):
            return parsed
    return value


def _antigravity_role_text(record: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    record_type = record.get("type")
    source = record.get("source")
    content = record.get("content")
    if not isinstance(content, str) or not content.strip():
        return None
    if record_type == "USER_INPUT" and source == "USER_EXPLICIT":
        text = strip_antigravity_user_request(content).strip()
        return ("user", text) if text else None
    if record_type == "PLANNER_RESPONSE" and source == "MODEL":
        text = content.strip()
        return ("assistant", text) if text else None
    return None


def file_uri_to_path(uri: str) -> str:
    """file:// URI → 本地文件系统路径（兼容 POSIX 与 Windows 盘符）。"""
    if not isinstance(uri, str) or not uri.strip():
        return ""
    raw = uri.strip()
    if not raw.lower().startswith("file://"):
        return raw
    parsed = urllib.parse.urlparse(raw)
    path = urllib.parse.unquote(parsed.path or "")
    if re.match(r"^/[A-Za-z]:(?:/|$)", path):
        path = path[1:]
    if parsed.netloc and parsed.netloc.lower() != "localhost":
        path = "//%s%s" % (parsed.netloc, path)
    return os.path.normpath(path) if path else ""


def antigravity_brain_roots(home: Optional[Path] = None) -> List[Path]:
    base = (home or Path.home()).expanduser()
    return [base / ".gemini" / variant / "brain" for variant in ANTIGRAVITY_VARIANTS]


def resolve_antigravity_transcript_path(path: Path) -> Path:
    """transcript.jsonl 旁存在完整未截断的 transcript_full.jsonl 时优先使用完整版。"""
    if path.name == "transcript.jsonl":
        full = path.with_name("transcript_full.jsonl")
        if full.is_file():
            return full
    return path


def is_antigravity_noise_jsonl(path: Path) -> bool:
    """目录递归扫描时排除 Antigravity 分片日志与已有 full 版时的紧凑版。"""
    lowered_parts = [part.lower() for part in path.parts]
    if "chunks" in lowered_parts and ".system_generated" in lowered_parts:
        return True
    if path.name == "transcript.jsonl" and path.with_name("transcript_full.jsonl").is_file():
        return True
    return False


def antigravity_session_id_from_path(path: Path) -> str:
    parts = path.parts
    for index, part in enumerate(parts):
        if part.lower() == "brain" and index + 1 < len(parts):
            candidate = parts[index + 1]
            if ANTIGRAVITY_UUID_RE.match(candidate):
                return candidate
    if ANTIGRAVITY_UUID_RE.match(path.stem):
        return path.stem
    for part in reversed(parts):
        if ANTIGRAVITY_UUID_RE.match(part):
            return part
    return ""


def antigravity_app_data_dir_for_path(path: Path) -> Optional[Path]:
    for parent in path.parents:
        if parent.name.lower() == "brain":
            return parent.parent
    return None


def _project_cwd_from_config(gemini_dir: Path, project_id: str) -> str:
    if not project_id:
        return ""
    project_file = gemini_dir / "config" / "projects" / ("%s.json" % project_id)
    try:
        data = json.loads(project_file.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError):
        return ""
    if not isinstance(data, dict):
        return ""
    resources = (data.get("projectResources") or {}).get("resources")
    if not isinstance(resources, list):
        return ""
    for item in resources:
        if not isinstance(item, dict):
            continue
        git_folder = item.get("gitFolder")
        uri = (
            git_folder.get("folderUri")
            if isinstance(git_folder, dict) and isinstance(git_folder.get("folderUri"), str)
            else item.get("folderUri")
        )
        if isinstance(uri, str) and uri.strip():
            resolved = file_uri_to_path(uri)
            if resolved:
                return resolved
    return ""


def lookup_antigravity_conversation_meta(
    path: Path, session_id: str = ""
) -> Dict[str, Any]:
    """从 <app_data_dir>/conversation_summaries.db 只读提取会话 cwd / 标题 / 子代理标记。"""
    sid = session_id or antigravity_session_id_from_path(path)
    meta: Dict[str, Any] = {
        "session_id": sid,
        "cwd": "",
        "title": "",
        "parent_conversation_id": "",
        "nesting_depth": 0,
        "is_subagent": False,
    }
    app_data_dir = antigravity_app_data_dir_for_path(path)
    if not sid or app_data_dir is None:
        return meta
    db_path = app_data_dir / "conversation_summaries.db"
    if db_path.is_file():
        conn: Optional[sqlite3.Connection] = None
        try:
            try:
                uri = db_path.resolve().as_uri() + "?mode=ro"
                conn = sqlite3.connect(uri, uri=True, timeout=2.0)
            except (OSError, ValueError, sqlite3.Error):
                conn = sqlite3.connect(str(db_path), timeout=2.0)
            row = conn.execute(
                "SELECT title, workspace_uris, project_id, parent_conversation_id, nesting_depth "
                "FROM conversation_summaries WHERE conversation_id = ?",
                (sid,),
            ).fetchone()
            if row is not None:
                title, raw_uris, project_id, parent_id, depth = row
                if isinstance(title, str) and title.strip():
                    meta["title"] = title.strip()
                if isinstance(raw_uris, str) and raw_uris.strip():
                    try:
                        uris = json.loads(raw_uris)
                    except ValueError:
                        uris = []
                    if isinstance(uris, list):
                        for item in uris:
                            if isinstance(item, str):
                                candidate_cwd = file_uri_to_path(item)
                                if candidate_cwd:
                                    meta["cwd"] = candidate_cwd
                                    break
                if not meta["cwd"] and isinstance(project_id, str) and project_id.strip():
                    meta["cwd"] = _project_cwd_from_config(app_data_dir.parent, project_id.strip())
                parent_str = str(parent_id or "").strip()
                depth_int = int(depth or 0)
                meta["parent_conversation_id"] = parent_str
                meta["nesting_depth"] = depth_int
                meta["is_subagent"] = bool(parent_str) or depth_int > 0
        except (OSError, ValueError, TypeError, sqlite3.Error):
            pass
        finally:
            if conn is not None:
                try:
                    conn.close()
                except sqlite3.Error:
                    pass
    if not meta["title"]:
        pbtxt = app_data_dir / "annotations" / ("%s.pbtxt" % sid)
        try:
            if pbtxt.is_file():
                raw_pb = pbtxt.read_text(encoding="utf-8", errors="replace")
                match = re.search(r'title:\s*"((?:[^"\\]|\\.)*)"', raw_pb)
                if match:
                    meta["title"] = json.loads('"%s"' % match.group(1)).strip()
        except (OSError, ValueError):
            pass
    return meta


def flatten_text(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, list):
        if any(isinstance(item, dict) and isinstance(item.get("type"), str) for item in value):
            return " ".join(
                part for part in (flatten_block(item) for item in value) if part
            )
        return " ".join(part for part in (flatten_text(item) for item in value) if part)
    if not isinstance(value, dict):
        return ""
    for key in ("text", "message", "content"):
        if key in value:
            text = flatten_text(value[key])
            if text:
                return text
    return ""


def flatten_block(item: Any) -> str:
    if isinstance(item, dict) and isinstance(item.get("type"), str):
        if item["type"].lower() not in TEXT_BLOCK_TYPES:
            return ""
    return flatten_text(item)


def _item_completed_role_text(record: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    if record.get("type") != "event_msg":
        return None
    payload = record.get("payload")
    if not isinstance(payload, dict) or payload.get("type") != "item_completed":
        return None
    item = payload.get("item")
    if not isinstance(item, dict):
        return None
    item_type = str(item.get("type") or "").lower()
    role = "user" if item_type == "usermessage" else "assistant" if item_type == "agentmessage" else ""
    if not role:
        return None
    # Codex Desktop persists progress updates as AgentMessage items too.  They
    # are visible in the UI, but they are not the completed turn result that a
    # session summary should archive.  Older item_completed records did not
    # carry ``phase``, so keep those as a compatibility fallback.
    phase = str(item.get("phase") or "").lower()
    if role == "assistant" and phase and phase != "final_answer":
        return None
    text = flatten_text(item.get("content") or item.get("message"))
    return (role, text) if text else None


def _legacy_codex_role_text(record: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    if record.get("type") != "event_msg":
        return None
    payload = record.get("payload")
    if not isinstance(payload, dict):
        return None
    payload_type = payload.get("type")
    if payload_type == "user_message":
        text = flatten_text(payload.get("message") or payload.get("content"))
        return ("user", text) if text else None
    if payload_type in ("agent_message", "assistant_message"):
        phase = str(payload.get("phase") or "").lower()
        if phase and phase != "final_answer":
            return None
        text = flatten_text(payload.get("message") or payload.get("content"))
        return ("assistant", text) if text else None
    return None


def _response_item_role_text(record: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    if record.get("type") != "response_item":
        return None
    payload = record.get("payload")
    if not isinstance(payload, dict) or payload.get("type") != "message":
        return None
    role = payload.get("role")
    if role not in ("user", "assistant"):
        return None
    phase = str(payload.get("phase") or "").lower()
    if role == "assistant" and phase and phase != "final_answer":
        return None
    content = payload.get("content")
    if role == "user" and isinstance(content, list):
        content = [
            block
            for block in content
            if not flatten_block(block).lstrip().lower().startswith(INJECTED_USER_PREFIXES)
        ]
    text = flatten_text(content)
    lowered = text.lstrip().lower()
    if role == "user" and lowered.startswith(INJECTED_USER_PREFIXES):
        return None
    if role == "assistant" and lowered.startswith(SYNTHETIC_ASSISTANT_PREFIXES):
        return None
    return (role, text) if text else None


def _mirror_key(pair: Tuple[str, str]) -> Tuple[str, str]:
    """Normalize response-only attachment markup before mirror comparison."""
    role, value = pair
    without_attachments = ATTACHMENT_WRAPPER_RE.sub(" ", value)
    return role, " ".join(without_attachments.split())


def extract_role_text(record: Dict[str, Any]) -> Optional[Tuple[str, str]]:
    """Extract one user/assistant record from Claude, Pi, Codex, or Antigravity JSONL."""
    antigravity = _antigravity_role_text(record)
    if antigravity:
        return antigravity

    item_completed = _item_completed_role_text(record)
    if item_completed:
        return item_completed

    record_type = record.get("type")
    message = record.get("message")
    if record_type in ("user", "assistant") and isinstance(message, dict):
        text = flatten_text(message.get("content"))
        return (record_type, text) if text else None
    if record_type == "message" and isinstance(message, dict):
        role = message.get("role")
        if role in ("user", "assistant"):
            text = flatten_text(message.get("content"))
            return (role, text) if text else None

    legacy_codex = _legacy_codex_role_text(record)
    if legacy_codex:
        return legacy_codex

    # ``response_item`` user messages can contain only injected app/context
    # blocks.  Return the filtered result directly so the generic payload
    # fallback below cannot re-introduce those blocks.
    if record.get("type") == "response_item":
        return _response_item_role_text(record)

    payload = record.get("payload")
    if isinstance(payload, dict):
        role = payload.get("role")
        if payload.get("type") == "message" and role in ("user", "assistant"):
            text = flatten_text(payload.get("content"))
            return (role, text) if text else None
        if role in ("user", "assistant"):
            text = flatten_text(payload.get("content"))
            return (role, text) if text else None
    return None


def extract_session_pairs(
    events: Iterable[Dict[str, Any]], source: Optional[str] = None
) -> List[Tuple[str, str]]:
    """Extract one canonical visible-message stream from a transcript.

    Codex rollout files duplicate assistant messages between ``item_completed``
    and ``response_item``.  Older files similarly pair legacy ``event_msg``
    messages with response items.  Prefer the richest visible-message family
    for Codex and only fall back when that family is absent.
    """
    records = list(events)
    if source == "codex":
        families = [
            [
                (index, pair)
                for index, record in enumerate(records)
                if (pair := extractor(record))
            ]
            for extractor in (
                _item_completed_role_text,
                _legacy_codex_role_text,
                _response_item_role_text,
            )
        ]
        # The canonical format can change inside one resumed rollout. Keep
        # both canonical families in event order, then match response mirrors
        # to the nearest canonical event. A global text counter is unsafe when
        # separate turns repeat a short prompt such as "continue".
        canonical = sorted([*families[0], *families[1]], key=lambda entry: entry[0])
        if canonical:
            response = families[2]
            mirrored: set[int] = set()
            for canonical_index, canonical_pair in canonical:
                canonical_key = _mirror_key(canonical_pair)
                candidates = [
                    (abs(response_index - canonical_index), position)
                    for position, (response_index, response_pair) in enumerate(response)
                    if position not in mirrored
                    and _mirror_key(response_pair) == canonical_key
                    and abs(response_index - canonical_index) <= 8
                ]
                if candidates:
                    mirrored.add(min(candidates)[1])
            merged = [
                *canonical,
                *(entry for position, entry in enumerate(response) if position not in mirrored),
            ]
            return [pair for _, pair in sorted(merged, key=lambda entry: entry[0])]
        if families[2]:
            return [pair for _, pair in families[2]]
    return [pair for record in records if (pair := extract_role_text(record))]


ORCA_WORKER_PREFIX_RE = re.compile(
    r"^\s*You\s+are\s+working\s+inside\s+Orca\b.*?\bdispatched\s+worker\b",
    re.IGNORECASE | re.DOTALL,
)
ORCA_SECTION_RE = re.compile(r"^[ \t]*===[ \t]*([^=\r\n]+?)[ \t]*===[ \t]*\r?$", re.MULTILINE)


def strip_orca_worker_envelope(text: str) -> str:
    """Keep only the TASK section of an Orca dispatch; bare envelopes are noise."""
    if not ORCA_WORKER_PREFIX_RE.match(text):
        return text
    sections = list(ORCA_SECTION_RE.finditer(text))
    for index, section in enumerate(sections):
        if section.group(1).strip() == "TASK":
            end = sections[index + 1].start() if index + 1 < len(sections) else len(text)
            return text[section.end():end].strip()
    return ""


FUNCTION_SHELL_CALL_NAMES = {"exec_command", "shell", "shell_command", "bash"}
CUSTOM_SHELL_CALL_NAMES = FUNCTION_SHELL_CALL_NAMES | {"exec"}
JS_EXEC_BRIDGE_RE = re.compile(r"""tools\.exec_command\(\s*\{\s*["']?cmd["']?\s*:\s*(["'])""")
_JS_STRING_ESCAPES = {"n": "\n", "r": "\r", "t": "\t", "b": "\b", "f": "\f", "v": "\v"}
# 派发模板含 worker_done 示例命令（--body "<3-sentence summary: ...>"），
# 尖括号占位的 body 不是完成汇报，必须丢弃。
WORKER_DONE_PLACEHOLDER_RE = re.compile(r"<.+>", re.DOTALL)


def unwrap_js_exec_command(command: str) -> str:
    """解开 codex JS 桥 ``tools.exec_command({cmd: "..."})`` 包装，返回内层 shell 命令。

    非包装文本原样返回；字面量转义（\\" 与 \\\\ 等）按 JS 字符串规则还原。
    """
    match = JS_EXEC_BRIDGE_RE.search(command)
    if not match:
        return command
    quote = match.group(1)
    chars: List[str] = []
    index = match.end()
    while index < len(command):
        char = command[index]
        if char == "\\" and index + 1 < len(command):
            escaped = command[index + 1]
            if escaped == "u" and index + 5 < len(command):
                try:
                    chars.append(chr(int(command[index + 2:index + 6], 16)))
                    index += 6
                    continue
                except ValueError:
                    pass
            chars.append(_JS_STRING_ESCAPES.get(escaped, escaped))
            index += 2
            continue
        if char == quote:
            break
        chars.append(char)
        index += 1
    return "".join(chars)


def _worker_done_command_summary(command: str) -> str:
    if not re.search(r"\borca\s+orchestration\s+send\b", command) or "worker_done" not in command:
        return ""
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|()\n")
        lexer.whitespace = " \t\r"
        tokens = list(lexer)
    except ValueError:
        return ""
    result = ""
    separators = set(";&|()\n")
    for index in range(len(tokens) - 2):
        if tokens[index:index + 3] != ["orca", "orchestration", "send"]:
            continue
        if index and not set(tokens[index - 1]).issubset(separators):
            continue
        options: Dict[str, str] = {}
        cursor = index + 3
        while cursor < len(tokens) and not set(tokens[cursor]).issubset(separators):
            token = tokens[cursor]
            flag, equals, value = token.partition("=")
            if flag in ("--type", "--subject", "--body"):
                if not equals and cursor + 1 < len(tokens):
                    cursor += 1
                    value = tokens[cursor]
                options[flag] = value
            cursor += 1
        if options.get("--type") == "worker_done" and options.get("--body", "").strip():
            body = options["--body"].strip()
            if WORKER_DONE_PLACEHOLDER_RE.fullmatch(body):
                continue
            subject = options.get("--subject", "").strip()
            result = "%s: %s" % (subject, body) if subject else body
    return result


def _shell_call_command(call: Dict[str, Any]) -> Any:
    arguments = call.get("arguments")
    if isinstance(arguments, str):
        try:
            arguments = json.loads(arguments)
        except ValueError:
            return None
    if not isinstance(arguments, dict):
        return None
    return arguments.get("command") or arguments.get("cmd")


def extract_worker_done_summary(events: Iterable[Dict[str, Any]]) -> str:
    """Read the last Orca completion summary from Pi/Codex shell tool calls."""
    result = ""
    for event in events:
        commands: List[Any] = []
        message = event.get("message")
        if event.get("type") == "message" and isinstance(message, dict) and message.get("role") == "assistant":
            content = message.get("content")
            if isinstance(content, list):
                commands.extend(
                    _shell_call_command(block)
                    for block in content
                    if isinstance(block, dict)
                    and block.get("type") == "toolCall"
                    and block.get("name") == "bash"
                )
        payload = event.get("payload")
        if event.get("type") == "response_item" and isinstance(payload, dict):
            name = str(payload.get("name", "")).rsplit(".", 1)[-1]
            if payload.get("type") == "function_call" and name in FUNCTION_SHELL_CALL_NAMES:
                commands.append(_shell_call_command(payload))
            elif payload.get("type") == "custom_tool_call" and name in CUSTOM_SHELL_CALL_NAMES:
                # codex exec 自定义工具：命令在 input 字符串里，常带 JS 桥包装
                commands.append(payload.get("input"))
        if event.get("type") == "PLANNER_RESPONSE" and isinstance(event.get("tool_calls"), list):
            for call in event["tool_calls"]:
                if isinstance(call, dict) and call.get("name") == "run_command":
                    args = call.get("args")
                    if isinstance(args, dict):
                        commands.append(unwrap_antigravity_arg(args.get("CommandLine")))
        for command in commands:
            if isinstance(command, list) and all(isinstance(part, str) for part in command):
                if len(command) >= 3 and command[1] in ("-c", "-lc"):
                    command = command[2]
                else:
                    command = " ".join(shlex.quote(part) for part in command)
            if not isinstance(command, str):
                continue
            summary = _worker_done_command_summary(unwrap_js_exec_command(command))
            if summary:
                result = summary
    return result


def choose_session_result(last_assistant: str, worker_done_summary: str) -> Tuple[str, bool]:
    """会话结果二选一，返回 (result, used_worker_done)。

    worker 常在 worker_done 后补一句「已发送」式薄收尾，而 --body 三句摘要信息量
    更高：摘要存在且（无助手文本或摘要更长）时用摘要，否则保留助手原文。
    """
    if worker_done_summary and (
        not last_assistant.strip() or len(worker_done_summary) > len(last_assistant.strip())
    ):
        return worker_done_summary, True
    return last_assistant, False


# ---------------------------------------------------------------------------
# chat-hub 微信信封处理
# ---------------------------------------------------------------------------
#
# chat-hub（.pi/extensions/chat-hub）投递的用户消息带三层包装：
#   [weixin dm from <chatId>]                                   ← 传输行
#   [chat-hub 可信逻辑说话人] profile_id/display_name/... [/…]   ← 身份封套（新版）
#   [入站微信语音 1: ... 微信侧自动转写（…）："真实文本"]          ← 媒体信封
# 不剥离时归档摘要的 700/700/1400 字符预算全被信封占满，真实内容（语音转写、
# 答题文本）完全丢失（2026-09-06 小樱桃数学测评会话事故）。语音转写是正文的
# 最佳代理，予以保留；无转写（微信未提供/失败）的语音消息剥离后为空，交由
# 调用方的噪声过滤处理。

CHAT_HUB_TRANSPORT_RE = re.compile(r"^\[[a-z]+\s+(?:dm|group)\s+from\s+[^\]\n]+\]")
CHAT_HUB_IDENTITY_BLOCK_RE = re.compile(
    r"\[chat-hub 可信逻辑说话人\](?P<block>.*?)\[/chat-hub 可信逻辑说话人\]",
    re.DOTALL,
)
CHAT_HUB_PROFILE_ID_RE = re.compile(r'profile_id:\s*"([^"]+)"')
CHAT_HUB_DISPLAY_NAME_RE = re.compile(r'display_name:\s*"([^"]+)"')
CHAT_HUB_MEDIA_LINE_RE = re.compile(r"^\[入站微信[^\]\n]*\]$")
CHAT_HUB_VOICE_TRANSCRIPT_RE = re.compile(r'不准确）："(?P<text>[^"\n]*)"\s*\]?\s*$')


def strip_chat_hub_envelope(text: str) -> Tuple[str, Optional[Dict[str, str]]]:
    """剥掉 chat-hub 微信信封，返回 (clean_text, speaker|None)。

    speaker 从身份封套解析（profile_id/display_name）；旧版无封套消息为 None。
    非 chat-hub 消息原样返回且 speaker 为 None（零影响普通会话）。
    """
    if not text:
        return text, None
    speaker: Optional[Dict[str, str]] = None
    match = CHAT_HUB_IDENTITY_BLOCK_RE.search(text)
    if match:
        block = match.group("block")
        speaker = {}
        profile = CHAT_HUB_PROFILE_ID_RE.search(block)
        display = CHAT_HUB_DISPLAY_NAME_RE.search(block)
        if profile:
            speaker["profile_id"] = profile.group(1)
        if display:
            speaker["display_name"] = display.group(1)
        text = CHAT_HUB_IDENTITY_BLOCK_RE.sub("\n", text)
    stripped = text.lstrip()
    transport = CHAT_HUB_TRANSPORT_RE.match(stripped)
    if not transport:
        if speaker is not None:
            return text.strip(), speaker
        return text, None
    text = stripped[transport.end():]
    kept: List[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if CHAT_HUB_MEDIA_LINE_RE.match(line):
            voice = CHAT_HUB_VOICE_TRANSCRIPT_RE.search(line)
            if voice:
                transcript = voice.group("text").strip()
                if transcript:
                    kept.append(transcript)
            continue
        kept.append(line)
    return "\n".join(kept).strip(), speaker


def chat_hub_speakers_from_pairs(
    pairs: Iterable[Tuple[str, str]]
) -> List[Dict[str, Any]]:
    """统计 chat-hub 会话的说话人（按用户消息数降序）；非 chat-hub 会话返回 []。

    排序首位即「对话主体」（消息数最多的说话人），用于归档标记记录。
    """
    order: List[str] = []
    stats: Dict[str, Dict[str, Any]] = {}
    for role, raw_text in pairs:
        if role != "user":
            continue
        _clean, speaker = strip_chat_hub_envelope(raw_text)
        if not speaker:
            continue
        key = speaker.get("profile_id") or speaker.get("display_name") or "unknown"
        entry = stats.get(key)
        if entry is None:
            entry = {
                "profile_id": speaker.get("profile_id") or "",
                "display_name": speaker.get("display_name") or "",
                "messages": 0,
            }
            stats[key] = entry
            order.append(key)
        entry["messages"] += 1
    speakers = [stats[key] for key in order]
    speakers.sort(key=lambda item: (-item["messages"], item["profile_id"]))
    return speakers


def chat_hub_speaker_names(speakers: List[Dict[str, Any]]) -> List[str]:
    return [
        name
        for name in (s.get("display_name") or s.get("profile_id") for s in speakers)
        if name
    ]


def chat_hub_speaker_note(speakers: List[Dict[str, Any]]) -> str:
    """会话主体标记文本（写入 distilled 开头）。主体 = 消息数最多的说话人。"""
    names = chat_hub_speaker_names(speakers)
    if not names:
        return ""
    if len(names) == 1:
        return "对话主体：%s（chat-hub 微信会话）。" % names[0]
    return "对话主体：%s（chat-hub 微信会话，参与者：%s）。" % (names[0], "、".join(names))


def chat_hub_speaker_title_prefix(speakers: List[Dict[str, Any]]) -> str:
    """标题前缀：单人「[小樱桃] 」，多人「[孙来兵+小樱桃] 」（多数派在前）。"""
    names = chat_hub_speaker_names(speakers)
    if not names:
        return ""
    if len(names) == 1:
        return "[%s] " % names[0]
    return "[%s] " % ("+".join(names))


_CHAT_HUB_PROJECT_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._:-]{0,127}$")


def chat_hub_project_for_speakers(
    speakers: List[Dict[str, Any]], owner_user_id: str
) -> Optional[str]:
    """chat-hub 会话的 project 路由：单一非机主说话人 → 其 profile_id 作为 project。

    机主本人、多人混合、无身份封套（legacy 会话）都返回 None（维持 cwd 派生），
    避免把可能含机主上下文的混合会话误归到他人 scope（机主私密记忆不外流）。
    返回的 project 与 profile_id 一致（如 xiaoyingtao），非法字符一律拒判。
    """
    owner = (owner_user_id or "").strip().lower()
    if not owner or len(speakers) != 1:
        return None
    profile_id = (speakers[0].get("profile_id") or "").strip().lower()
    if not profile_id or profile_id == owner:
        return None
    if not _CHAT_HUB_PROJECT_ID_RE.match(profile_id):
        return None
    return profile_id
