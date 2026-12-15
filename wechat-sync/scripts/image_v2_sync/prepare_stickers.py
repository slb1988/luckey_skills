"""Verify approved offline sticker originals and prepare a new collection request only."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from export_published import Parser
from published_export.archive import production_root
from published_export.common import Refused, encode
from collection_export.stickers import prepare_images


def run(argv):
    parser = Parser(description=__doc__, allow_abbrev=False)
    actions = parser.add_subparsers(dest="action", required=True)
    for name in ("plan", "prepare"):
        op = actions.add_parser(name, allow_abbrev=False)
        op.add_argument("--request", required=True, type=Path)
        op.add_argument("--inputs", required=True, type=Path)
        if name == "prepare":
            op.add_argument("--expect", required=True, help="plan_sha256")
    args = parser.parse_args(argv)
    return prepare_images(production_root(), args.request, args.inputs, getattr(args, "expect", None))


if __name__ == "__main__":
    os.umask(0o077)
    try:
        print(encode(run(sys.argv[1:])), flush=True)
    except Refused as exc:
        sys.exit("拒绝：" + str(exc))
    except Exception as exc:
        sys.exit("拒绝：" + type(exc).__name__ + "，请核对本地表情文件和选区")
