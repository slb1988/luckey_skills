"""Inspect one authorized backup, then export selected favorites, stickers or own Moments."""
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from export_published import Parser, time_arg
from published_export.archive import production_root
from published_export.common import Refused, directory, encode, require
from collection_export.package import export, project, verify
from collection_export.source import DATABASES, Scope, open_source


def arguments(argv):
    parser = Parser(description="独立备份：只读检查结构、确认选区、导出、校验。不连接微信。", allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("inspect", "plan", "export", "verify"):
        cmd = commands.add_parser(name, allow_abbrev=False)
        if name == "verify":
            cmd.add_argument("--job", required=True)
            cmd.add_argument("--expect", required=True, help="manifest_sha256")
            continue
        cmd.add_argument("--kind", choices=tuple(DATABASES), required=True)
        cmd.add_argument("--backup", type=Path, required=True, help="Data 卷上的独立私有备份，绝对路径")
        cmd.add_argument("--group", default="", help="仅表情：favorites、custom 或 package:<专辑ID>")
        if name == "inspect":
            continue
        cmd.add_argument("--owner", required=True, help="经本人确认的备份账号 ID")
        cmd.add_argument("--schema", required=True, help="inspect 返回的 schema_sha256")
        cmd.add_argument("--id", action="append", help="收藏或动态 ID，可重复")
        cmd.add_argument("--since", type=time_arg)
        cmd.add_argument("--until", type=time_arg)
        cmd.add_argument("--type", type=int, help="收藏类型")
        cmd.add_argument("--query", default="")
        cmd.add_argument("--media-sha256", default="", help="已审核 export-media.json 的 SHA-256")
        if name == "export":
            cmd.add_argument("--expect", required=True, help="plan_sha256")
    return parser.parse_args(argv)


def run(argv):
    args = arguments(argv)
    root = production_root()
    if args.action == "verify":
        require(re.fullmatch("[0-9a-f]{32}", args.job), "任务编号无效")
        dev = root.stat().st_dev
        jobs = directory(root / "exports", dev, private=True)
        return dict(verify(jobs / args.job, dev, args.expect), state="verified")
    require(not args.group or args.kind == "stickers", "仅表情可以指定分类")
    if args.action == "inspect":
        with open_source(root, args.backup, Scope(args.kind, args.group)) as (_, columns, schema):
            return dict(state="schema_only", schema_sha256=schema, kind=args.kind, tables=sorted(columns))
    scope = Scope(args.kind, args.group, args.owner, args.since, args.until, tuple(args.id or ()),
                  args.type, args.query, args.media_sha256)
    if args.action == "plan":
        return dict(project(root, args.backup, scope, args.schema)[0], state="planned")
    return export(root, args.backup, scope, args.schema, args.expect)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        print(encode(run(sys.argv[1:])), flush=True)
    except Refused as exc:
        sys.exit("拒绝：" + str(exc))
    except KeyboardInterrupt:
        sys.exit("已中断；请核对任务目录")
    except Exception as exc:
        sys.exit("拒绝：" + type(exc).__name__ + "，请核对备份结构、选区和运行环境")
