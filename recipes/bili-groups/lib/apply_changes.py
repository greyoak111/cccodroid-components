"""Apply {mid: group | [groups]} corrections. addUsers has replace semantics.

用法:
  bili-groups apply --dry          # 只看计划，不改账号
  bili-groups apply                # 真正执行
changes.json 格式:
  {"用户mid": "分组名", "另一用户mid": ["分组A", "分组B"]}
"""

import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import bili

CHUNK = 25
SLEEP = 0.9
RETRIES = 4


def _normalize_target_groups(raw_val):
    if isinstance(raw_val, str):
        name = raw_val.strip()
        if not name:
            raise ValueError("分组名不能为空字符串")
        return (name,)
    if isinstance(raw_val, list):
        names = []
        for item in raw_val:
            if not isinstance(item, str) or not item.strip():
                raise ValueError(f"分组列表包含无效名称: {item!r}")
            names.append(item.strip())
        dedup = tuple(dict.fromkeys(names))
        if not dedup:
            raise ValueError("分组列表不能为空")
        return dedup
    raise TypeError(f"目标分组必须是字符串或字符串列表: {raw_val!r}")


def apply_changes_file(changes_path, *, dry=False, sleep_fn=None):
    path = os.path.expanduser(changes_path)
    if not os.path.exists(path):
        raise bili.BiliError(
            f'未找到变更文件（{path}）。请先写入 JSON，例如: {{"12345": "分组名"}}'
        )
    try:
        with open(path, encoding="utf-8") as f:
            changes = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise bili.BiliError(f"无法解析变更文件（{path}）: {e}") from e
    if not isinstance(changes, dict):
        raise bili.BiliError("changes.json 顶层必须是 JSON 对象（{mid: 分组名}）")
    if not changes:
        print("[empty] changes.json 为空，没有需要应用的变更", flush=True)
        return {"ok": True, "moved": 0, "failed": [], "skipped": 0}

    tags = bili.api_get("/x/relation/tags") or []
    if not isinstance(tags, list):
        tags = []
    name2id = {
        t["name"]: str(t["tagid"])
        for t in tags
        if isinstance(t, dict) and "name" in t and "tagid" in t
    }

    parsed_by_mid = {}
    invalid_entries = 0
    for raw_mid, raw_g in changes.items():
        try:
            fids = bili.parse_fids(str(raw_mid))
            if len(fids) != 1:
                raise ValueError(f"无效 mid: {raw_mid!r}")
            group_tuple = _normalize_target_groups(raw_g)
        except (TypeError, ValueError) as e:
            invalid_entries += 1
            print(f"[skip-invalid] {raw_mid!r}: {e}", file=sys.stderr, flush=True)
            continue
        mid = fids[0]
        if mid in parsed_by_mid:
            print(
                f"[warn-dup-mid] {mid} 在 changes.json 中重复出现，以后者为准",
                file=sys.stderr,
                flush=True,
            )
        parsed_by_mid[mid] = group_tuple

    by_target = {}
    label_by_key = {}
    unknown_by_key = {}
    for mid, group_tuple in parsed_by_mid.items():
        missing = [g for g in group_tuple if g not in name2id]
        if missing:
            u_key = tuple(sorted(group_tuple))
            unknown_by_key.setdefault(u_key, []).append(mid)
            continue
        tagids = tuple(
            sorted(
                dict.fromkeys(name2id[g] for g in group_tuple),
                key=int,
            )
        )
        by_target.setdefault(tagids, []).append(mid)
        if tagids not in label_by_key:
            id2name = {name2id[g]: g for g in group_tuple}
            label_by_key[tagids] = "+".join(id2name[tid] for tid in tagids)

    cookies = None if dry else bili.load_cookies()
    do_sleep = time.sleep if sleep_fn is None else sleep_fn

    total_moved = 0
    total_failed = []
    skipped_unknown = 0
    planned = 0
    groups_executed = 0

    for u_key, mids in unknown_by_key.items():
        missing = [g for g in u_key if g not in name2id]
        label = "+".join(u_key)
        skipped_unknown += len(mids)
        print(
            f"[skip-unknown-group] {label} (缺少: {','.join(missing)}): {len(mids)}",
            flush=True,
        )

    for tagids, mids in by_target.items():
        label = label_by_key[tagids]
        tagids_str = ",".join(tagids)
        if dry:
            planned += len(mids)
            print(
                f"[dry] {label}: {len(mids)} users -> tagids {tagids_str}",
                flush=True,
            )
            continue

        if groups_executed > 0 and SLEEP > 0:
            do_sleep(SLEEP)

        def _on_retry(attempt, offset, err, wait, *, _label=label):
            print(
                f"[retry {attempt}] {_label} @{offset} {err} (wait {wait}s)",
                flush=True,
            )

        def _on_progress(moved, total, chunk, err, *, _label=label):
            if err is None:
                print(f"[set] {_label} {moved}/{total}", flush=True)
            else:
                print(
                    f"[fail] {_label} +{len(chunk)} users failed: {err}",
                    file=sys.stderr,
                    flush=True,
                )

        res = bili.assign_users(
            mids,
            list(tagids),
            chunk_size=CHUNK,
            sleep=SLEEP,
            retries=RETRIES,
            cookies=cookies,
            progress_cb=_on_progress,
            retry_cb=_on_retry,
            sleep_fn=do_sleep,
        )
        groups_executed += 1
        total_moved += res["moved"]
        total_failed.extend(res["failed"])

    if dry:
        print(
            f"== dry summary == planned={planned} "
            f"skipped_unknown={skipped_unknown} invalid={invalid_entries}",
            flush=True,
        )
    else:
        print(
            f"== summary == moved={total_moved} failed={len(total_failed)} "
            f"skipped_unknown={skipped_unknown} invalid={invalid_entries}",
            flush=True,
        )
        try:
            print("== counts ==", flush=True)
            latest_tags = bili.api_get("/x/relation/tags", cookies=cookies) or []
            if isinstance(latest_tags, list):
                for t in latest_tags:
                    if isinstance(t, dict):
                        print(
                            f"{t.get('tagid')}\t{t.get('name')}\t{t.get('count')}",
                            flush=True,
                        )
        except bili.BiliError as e:
            print(
                f"[warn] 拉取最新分组人数失败（不影响已完成写入）: {e}",
                file=sys.stderr,
                flush=True,
            )

    return {
        "ok": not total_failed,
        "moved": total_moved,
        "failed": total_failed,
        "skipped": skipped_unknown,
        "invalid": invalid_entries,
    }


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="bili-groups apply",
        description="按 changes.json 批量设置关注分组（替换语义）",
    )
    p.add_argument("--dry", action="store_true", help="仅预览变更计划，不修改账号")
    p.add_argument(
        "--file",
        default=None,
        help="指定变更 JSON 路径（默认 <BILI_GROUPS_DATA>/changes.json）",
    )
    args = p.parse_args(argv)
    changes_path = args.file or os.path.join(bili.get_data_dir(), "changes.json")
    try:
        res = apply_changes_file(changes_path, dry=args.dry)
    except KeyboardInterrupt:
        print("\n已取消", file=sys.stderr)
        raise SystemExit(130) from None
    except (bili.BiliError, ValueError, TypeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        raise SystemExit(1) from None
    if not res["ok"]:
        raise SystemExit(1)


if __name__ == "__main__":
    main()
