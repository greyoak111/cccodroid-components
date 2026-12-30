"""Very compact review view: 5 snippets x 30 chars per user.

用法: bili-groups review [起始] [结束]
"""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import bili
import digest_view


def render_review(data_dir, start=0, end=None, *, stream=None):
    out = sys.stdout if stream is None else stream
    content_path = os.path.join(data_dir, "content.json")
    if not os.path.exists(content_path):
        raise bili.BiliError(
            f"未找到内容缓存（{content_path}），请先运行: bili-groups fetch-content"
        )
    try:
        with open(content_path, encoding="utf-8") as f:
            payload = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise bili.BiliError(f"无法读取 {content_path}: {e}") from e
    raw_users = payload.get("users") if isinstance(payload, dict) else None
    content = raw_users if isinstance(raw_users, list) else []
    tag_names = digest_view.load_tag_names(data_dir)

    lo = max(0, start)
    hi = len(content) if end is None else max(lo, end)
    for i, u in enumerate(content[lo:hi], lo):
        if not isinstance(u, dict):
            continue
        raw_tags = u.get("tags")
        if raw_tags is None:
            g = "?"
        else:
            tag_items = raw_tags if isinstance(raw_tags, list) else [raw_tags]
            g = ",".join(tag_names.get(str(t), str(t)) for t in tag_items) or "-"
        raw_titles = u.get("titles")
        items = raw_titles if isinstance(raw_titles, list) else []
        snippet = " | ".join(str(t)[:30] for t in items[:5])
        if not snippet:
            raw_dyn = u.get("dyn")
            dyn = raw_dyn if isinstance(raw_dyn, list) else []
            snippet = "【无投稿】" + " ".join(str(d)[:26] for d in dyn[:5])
        uname = bili.sanitize_tsv(u.get("uname"))[:12]
        mid = str(u.get("mid", ""))
        print(f"{i:3d} {mid} {uname} [{g}] {snippet}", file=out)


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="bili-groups review",
        description="按分段打印超紧凑预览视图（每条最多 5 个 30 字标题片段）",
    )
    p.add_argument("start", nargs="?", type=int, default=0, help="起始索引（默认 0）")
    p.add_argument("end", nargs="?", type=int, default=None, help="结束索引（不含）")
    p.add_argument("--data-dir", default=None, help="覆盖数据目录")
    args = p.parse_args(argv)
    try:
        render_review(
            os.path.expanduser(args.data_dir) if args.data_dir else bili.get_data_dir(),
            start=args.start,
            end=args.end,
        )
    except BrokenPipeError:
        return
    except (bili.BiliError, ValueError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
