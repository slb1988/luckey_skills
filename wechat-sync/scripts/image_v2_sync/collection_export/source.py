"""One plain SQLite backup at a time. Inspection reads schema, never account rows."""
from contextlib import contextmanager, ExitStack, closing
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import stat as file_stat

from published_export.common import directory, encode, regular, require

DATABASES = {"favorites": "favorite/favorite.db", "moments": "sns/sns.db",
             "stickers": "emoticon/emoticon.db"}
STICKER_ORDER = {"favorites": "kFavEmoticonOrderTable", "custom": "kCustomEmoticonOrderTable"}
PACKAGES = "kStoreEmoticonPackageTable"
MEMBERS = "kStoreEmoticonFilesTable"
CAPTIONS = "kStoreEmoticonCaptionsTable"
STICKERS = "kNonStoreEmoticonTable"


@dataclass(frozen=True)
class Scope:
    kind: str
    group: str = ""
    owner: str = ""
    since: int = None
    until: int = None
    ids: tuple = ()
    favorite_type: int = None
    query: str = ""
    media_sha256: str = ""

    def validate(self):
        require(self.kind in DATABASES, "未支持的备份类别")
        if self.kind == "stickers":
            require(self.group in STICKER_ORDER or re.fullmatch(r"package:[A-Za-z0-9_.-]{1,128}", self.group),
                    "请选择收藏表情、自定义表情或一个专辑 ID")
            require(not self.ids and self.since is None and self.until is None and self.favorite_type is None,
                    "表情只接受分类和关键词筛选")
        else:
            require(not self.group, "只有表情可以指定分类")
            if self.since is None and self.until is None:
                require(self.ids, "请明确指定条目 ID 或完整起止时间")
            else:
                require(self.since is not None and self.until is not None and self.since < self.until,
                        "起止时间无效")
            max_id = (1 << (64 if self.kind == "moments" else 63)) - 1
            require(len(self.ids) <= 400 and len(self.ids) == len(set(self.ids)) and
                    all(re.fullmatch("[1-9][0-9]{0,19}", v) and int(v) <= max_id for v in self.ids),
                    "条目 ID 重复或无效")
            if self.favorite_type is not None:
                require(self.kind == "favorites" and 0 < self.favorite_type <= 0xffffffff, "收藏类型无效")
        require(self.owner and self.owner.strip() == self.owner, "请明确本人账号")
        require(not self.query or self.query.strip(), "关键词不能为空白")
        if self.media_sha256:
            require(re.fullmatch("[a-f0-9]{64}", self.media_sha256), "资源清单摘要无效")


def required_tables(kind, group):
    if kind == "favorites":
        return {"fav_db_item": ("local_id", "flag", "type", "update_time", "content")}, {}
    if kind == "moments":
        return {"SnsTimeLine": ("tid", "user_name", "content")}, {}
    require(kind == "stickers", "未知类别")
    if group in STICKER_ORDER:
        return {STICKER_ORDER[group]: ("md5",)}, {
            STICKERS: ("md5", "caption"), CAPTIONS: ("package_id", "md5", "language", "caption")}
    require(re.fullmatch(r"package:[A-Za-z0-9_.-]{1,128}", group), "请指定表情分类")
    return ({PACKAGES: ("package_id", "package_name", "remove_time"),
             MEMBERS: ("package_id", "md5", "sort_order")},
            {CAPTIONS: ("package_id", "md5", "language", "caption")})


def structure(db, kind, group):
    required, optional = required_tables(kind, group)
    tables = {name: typ for schema, name, typ, *_ in db.execute("PRAGMA main.table_list") if schema == "main"}
    columns = {}
    for table, names in {**required, **optional}.items():
        if table in optional and table not in tables:
            continue
        require(tables.get(table) == "table", "指定备份缺少受支持的实体表")
        fields = {}
        for _, name, _, _, _, _, hidden in db.execute("SELECT * FROM pragma_table_xinfo(?)", (table,)):
            # Identifiers inserted into SQL below must be one of these two known spellings.
            key = name.removesuffix("_") if kind == "stickers" else name
            if key in names or (table == STICKERS and key == "product_id"):
                require(hidden == 0 and key not in fields, "列重复或不是普通字段")
                fields[key] = '"' + name + '"'
        require(all(k in fields for k in names), "指定备份字段不兼容")
        columns[table] = fields
    return columns


def checked_backup(root, backup):
    require(backup.is_absolute() and root.parent in backup.parents and root not in backup.parents
            and backup != root and "db_storage" not in backup.parts, "只接受 Data 卷上独立的私有备份")
    return directory(backup, root.stat().st_dev, private=True)


def shm_identity(path, device):
    # The wal-index may be updated by readers. Never close an unrelated fd on a locked inode.
    info = path.lstat()
    require(file_stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_dev == device, "共享内存文件不安全")
    return info.st_ino


@contextmanager
def open_source(root, backup, scope):
    checked_backup(root, backup)
    path = backup / DATABASES[scope.kind]
    dev = root.stat().st_dev
    with ExitStack() as stack:
        stream = stack.enter_context(regular(path, dev))
        header = stream.read(100)
        require(len(header) == 100 and header.startswith(b"SQLite format 3\0"), "需要可直接读取的 SQLite 备份")
        wal = Path(str(path) + "-wal")
        shm = Path(str(path) + "-shm")
        require(not os.path.lexists(str(path) + "-journal"), "请提供已静止且无待恢复事务的备份")
        if header[18:20] == b"\x02\x02" or os.path.lexists(wal) or os.path.lexists(shm):
            require(wal.is_file() and shm.is_file(), "WAL 备份缺少配套文件，请使用一致逻辑快照")
            stack.enter_context(regular(wal, dev))
            shm_id = shm_identity(shm, dev)
        else:
            shm_id = None
        stat = path.stat()
        identity = [str(path), stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns]
        if shm_id is not None:
            w = wal.stat()
            identity.extend([w.st_ino, w.st_size, w.st_mtime_ns])
        db = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=0)))
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("PRAGMA temp_store=MEMORY")
        db.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, 16 * 1024**2)
        db.execute("BEGIN")
        cols = structure(db, scope.kind, scope.group)
        key = hashlib.sha256(encode([identity, scope.kind, scope.group, cols]).encode()).hexdigest()
        yield db, cols, key
        if shm_id is not None:
            require(shm_identity(shm, dev) == shm_id, "备份共享内存文件已变化")
        else:
            require(not os.path.lexists(wal) and not os.path.lexists(shm), "备份出现并发写入")
        require(not os.path.lexists(str(path) + "-journal"), "备份出现并发写入")
