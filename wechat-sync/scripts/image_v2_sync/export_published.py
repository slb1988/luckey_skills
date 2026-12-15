"""Export an explicitly selected subset of the already published archive. No sync or HTTP."""
import argparse
from datetime import datetime
import os
from pathlib import Path
import re
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from published_export.archive import production_root, snapshot
from published_export.bundle import export, verify
from published_export.common import Refused, directory, encode, require
from published_export.selection import Options, scan


def time_arg(text):
    value = datetime.fromisoformat(text)
    if value.microsecond:
        raise ValueError("second precision required")
    return int(value.timestamp())


class Parser(argparse.ArgumentParser):
    def error(self, message):
        self.exit(2, "参数无效；请使用 --help 查看范围和格式\n")


def arguments(argv):
    cli = Parser(description="从正式归档限定导出；不采集、不发布、不联网。")
    cli.add_argument("action", choices=("plan", "export", "verify"), nargs="?", default="plan")
    cli.add_argument("--conversation", action="append", help="已授权的精确会话 ID，可重复")
    cli.add_argument("--since", type=time_arg, help="ISO 日期或时间，含起点，默认本地时区")
    cli.add_argument("--until", type=time_arg, help="不含终点")
    cli.add_argument("--sender", help="精确发送者 ID")
    cli.add_argument("--type", type=int, help="基础类型（低 32 位）")
    cli.add_argument("--subtype", type=int, help="卡片子类型")
    cli.add_argument("--query", default="", help="可见正文包含，不查原始 XML")
    cli.add_argument("--exclude-system", action="store_true")
    cli.add_argument("--forwards", choices=("summary", "expand"), help="有筛选时默认仅摘要，其他情况展开")
    cli.add_argument("--format", action="append", choices=("md", "jsonl", "html"), help="可重复，默认三种")
    cli.add_argument("--media", choices=("none", "linked"), default="none")
    cli.add_argument("--skip", action="append", choices=("image", "video", "voice", "file"))
    cli.add_argument("--originals", action="store_true", help="额外复制已证明的语音和视频原件")
    cli.add_argument("--expect", help="export 要求 plan_sha256；verify 可指定 manifest_sha256")
    cli.add_argument("--job", help="校验已导出任务的包内清单和文件")
    args = cli.parse_args(argv)
    if args.action == "verify":
        require(re.fullmatch("[0-9a-f]{32}", args.job or ""), "请提供 --job 任务编号")
        return args, None
    require(args.conversation and not args.job, "请明确指定会话 ID")
    require(args.action != "export" or args.expect, "请先预检并提供 --expect")
    require(all(n is None or 0 <= n <= 0xffffffff for n in (args.type, args.subtype)), "类型范围无效")
    require(args.sender is None or args.sender.strip(), "发送者不能为空")
    require(not args.query or args.query.strip(), "关键词不能为空白")
    filtered = any(x is not None for x in (args.since, args.until, args.sender, args.type, args.subtype)) or bool(args.query)
    expand = args.forwards == "expand" if args.forwards else not filtered
    return args, Options(tuple(args.conversation), args.since, args.until, args.sender, args.type,
                         args.subtype, args.query, args.exclude_system, expand, args.media == "linked",
                         args.originals, tuple(sorted(set(args.skip or ()))),
                         tuple(sorted(set(args.format or ("md", "jsonl", "html")))))


def run(argv):
    args, options = arguments(argv)
    root = production_root()
    if args.action == "verify":
        device = root.stat().st_dev
        jobs = directory(root / "exports", device, private=True)
        return dict(verify(jobs / args.job, device, args.expect), state="verified")
    if args.action == "plan":
        with snapshot(options.linked) as source:
            return dict(scan(source, options).summary, state="planned")
    return export(root, options, args.expect)


if __name__ == "__main__":
    os.umask(0o077)
    try:
        print(encode(run(sys.argv[1:])), flush=True)
    except Refused as exc:
        sys.exit("拒绝：" + str(exc))
    except BlockingIOError:
        sys.exit("拒绝：采集或更新锁忙")
    except KeyboardInterrupt:
        sys.exit("已中断；请核对任务目录后再操作")
    except Exception as exc:
        sys.exit("拒绝：" + type(exc).__name__ + "，请核查发布状态、档案和运行环境")
