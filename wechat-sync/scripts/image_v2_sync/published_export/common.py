import json
import math
import os
import stat
from contextlib import contextmanager
from pathlib import Path


class Refused(ValueError):
    """Only fixed diagnostics may leave the process."""


def require(value, message):
    if not value:
        raise Refused(message)


def encode(obj):
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, sort_keys=True,
                      separators=(",", ":")).replace("\u0085", "\\u0085").replace(
                          "\u2028", "\\u2028").replace("\u2029", "\\u2029")


def strict(text):
    def pairs(items):
        result = dict(items)
        require(len(result) == len(items), "JSON 字段重复")
        return result

    def number(value):
        require(math.isfinite(float(value)), "JSON 数字无效")
        return float(value)

    return json.loads(text, object_pairs_hook=pairs, parse_float=number, parse_constant=number)


def directory(path, device, private=False):
    path = Path(path)
    require(path.resolve(strict=True) == path and path.is_dir() and path.stat().st_dev == device,
            "目录缺失、重定向或跨卷")
    if private:
        require(not path.stat().st_mode & 0o077 and path.stat().st_uid == os.getuid(), "目录必须私有")
    return path


@contextmanager
def regular(path, device, private=False):
    directory(path.parent, device)
    before = path.lstat()
    require(stat.S_ISREG(before.st_mode) and before.st_nlink == 1 and before.st_dev == device, "文件或链接不安全")
    if private:
        require(not before.st_mode & 0o077 and before.st_uid == os.getuid(), "文件必须私有")

    def stamp(s):
        return s.st_dev, s.st_ino, s.st_size, s.st_mode, s.st_nlink, s.st_mtime_ns, s.st_ctime_ns

    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        require(stamp(before) == stamp(os.fstat(stream.fileno())), "文件发生变化")
        yield stream
        require(stamp(before) == stamp(os.fstat(stream.fileno())) == stamp(path.lstat()), "文件发生变化")
