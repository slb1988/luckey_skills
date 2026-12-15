"""The CLI has no caller-supplied production root, database, lock or runtime."""
import ast
import os
import sqlite3
import sys
from contextlib import contextmanager, closing
from dataclasses import dataclass
from pathlib import Path

from .common import directory, regular, require

ROOT = Path("/Volumes/Data/wechat-sync")
PYTHON = Path("/Users/sun/Library/Application Support/violoop/pc/runtime/python/venv/bin/python3")
RESERVE = 10 * 1024**3
PK = ("source", "generation", "table_name", "local_id")
SEMANTICS = (*PK, "conversation", "server_id", "fingerprint", "sender", "create_time", "message_type", "content")
COLS = ("source", "generation", "table_name", "local_id", "server_id", "conversation", "sender",
        "create_time", "message_type", "content", "decode_status", "raw_json", "fingerprint",
        "deleted", "first_seen", "updated_at")


@dataclass
class Snapshot:
    db: sqlite3.Connection
    root: Path
    checkpoint: str
    self_id: str
    excluded: object
    validate: object
    approved_images: object
    voice_revisions: frozenset


def production_root():
    require(os.path.ismount(ROOT.parent), "Data 未挂载")
    require(Path(sys.executable) == PYTHON and PYTHON.is_file(), "请使用已绑定的 Violoop Python")
    directory(ROOT, ROOT.parent.stat().st_dev, private=True)
    tmp = directory(ROOT / "collector/work/tmp", ROOT.stat().st_dev, private=True)
    os.environ.update(TMPDIR=str(tmp), SQLITE_TMPDIR=str(tmp))
    return ROOT


def viewer_contract(root):
    # all_server initializes its entire conversation list on import. Read only
    # the two literal declarations; never run that module or ship private pins.
    with regular(root / "backend/all_server.py", root.stat().st_dev) as stream:
        tree = ast.parse(stream.read(256 * 1024))
    owner = None
    revisions = None
    for node in tree.body:
        if not isinstance(node, ast.Assign) or len(node.targets) != 1:
            continue
        name = ast.unparse(node.targets[0])
        if name == "base.SELF_ID":
            owner = ast.literal_eval(node.value)
        if name == "APPROVED_REVISIONS":
            call = node.value
            require(isinstance(call, ast.Call) and ast.unparse(call.func) == "frozenset" and
                    len(call.args) == 1 and not call.keywords, "语音修订契约不匹配")
            revisions = frozenset(ast.literal_eval(call.args[0]))
    require(isinstance(owner, str) and owner and revisions is not None, "展示契约已变化")
    return owner, revisions


@contextmanager
def snapshot(linked):
    root = production_root()
    sys.path.insert(0, str(root))
    from production_fast_core import release_root, held_locks, ro, Ledger, digest, schema, path_ok
    from production_deploy import TARGET, MEDIA, LEDGERS, WORKER, check_scope
    from production_rollback import check_idle, read_json
    from fast_publish import target_token
    from media_lifecycle import cp_read, pins
    from importer import token
    from archive_scope import excluded
    from production_row_contract import validate_row
    from backend.image_revision import approved_assets

    require(TARGET == root / "data/all-current-messages.sqlite3" and MEDIA == root / "data/chat.sqlite",
            "档案路径已变化")
    with held_locks([root / "runtime/update.lock", WORKER]):
        release_root(root)
        check_idle(LEDGERS)
        require(read_json(path_ok(root / "runtime/fast-active.json")) == read_json(LEDGERS / "lifecycle.json"),
                "fast 标记不匹配")
        owner, revisions = viewer_contract(root)
        with closing(ro(TARGET)) as db, closing(ro(MEDIA)) as media:
            db.execute("BEGIN")
            media.execute("BEGIN")
            check_scope(db)
            cp = cp_read(db)
            Ledger(LEDGERS / "publish.ledger").reconcile(target_token(db))
            receipt = token(media, True)
            Ledger(LEDGERS / "media.ledger").reconcile(receipt)
            require(receipt and receipt == cp["media_token"] and cp["target_schema"] == digest(schema(db))
                    and cp["media_schema"] == digest(schema(media)) and cp["media_release"]["pins"] == pins()
                    and cp["media_release"]["enabled"] is True, "发布或媒体快照状态不一致")
            if linked:
                db.execute("ATTACH DATABASE ? AS legacy", (MEDIA.as_uri() + "?mode=ro",))
                require(db.execute("PRAGMA query_only").fetchone()[0] == 1, "非只读连接")
            db.row_factory = sqlite3.Row
            yield Snapshot(db, root, digest(cp), owner, excluded, validate_row, approved_assets, revisions)
