"""Print a compact per-user view of content.json for manual re-bucketing."""

import argparse
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import bili


def load_tag_names(data_dir):
    tag_file = os.path.join(data_dir, "tag_names.json")
    if os.path.exists(tag_file):
        try:
            with open(tag_file, encoding="utf-8") as f:
                raw = json.load(f)
            if isinstance(raw, dict):
                return {str(k): str(v) for k, v in raw.items()}
        except (OSError, json.JSONDecodeError):
            pass
    try:
        tags = bili.api_get("/x/relation/tags") or []
        return {
            str(t["tagid"]): str(t["name"])
            for t in tags
            if isinstance(t, dict) and "tagid" in t and "name" in t
        }
    except (bili.BiliError, OSError, ValueError):
        return {}


def render_digest(data_dir, start=0, end=None, *, stream=None):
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
    tag_names = load_tag_names(data_dir)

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
        titles = raw_titles if isinstance(raw_titles, list) else []
        raw_dyn = u.get("dyn")
        dyn = raw_dyn if isinstance(raw_dyn, list) else []
        txt = " | ".join(str(t)[:38] for t in titles[:6])
        if not txt:
            txt = "【无投稿】" + " / ".join(str(d)[:34] for d in dyn[:4])
        sign = bili.sanitize_tsv(u.get("sign"))[:30]
        uname = bili.sanitize_tsv(u.get("uname"))[:14]
        mid = str(u.get("mid", ""))
        print(f"{i:3d} {mid} {uname} [{g}] {txt}", file=out)
        if not titles and not dyn:
            print(f"      sign: {sign}", file=out)


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="bili-groups digest",
        description="按分段打印 content.json 摘要视图（含无投稿用户的简介）",
    )
    p.add_argument("start", nargs="?", type=int, default=0, help="起始索引（默认 0）")
    p.add_argument("end", nargs="?", type=int, default=None, help="结束索引（不含）")
    p.add_argument("--data-dir", default=None, help="覆盖数据目录")
    args = p.parse_args(argv)
    try:
        render_digest(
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
