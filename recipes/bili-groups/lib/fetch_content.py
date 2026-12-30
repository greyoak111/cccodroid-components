"""Fetch recent video titles + current group tags for every following.

先跑 bili-groups dump，再跑本脚本。--dyn-only 只抓动态，更轻、风控更少。
输出 content.json、tag_names.json 与 digest.tsv。
"""

import argparse
import hashlib
import json
import os
import random
import sys
import time
import urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import bili

MIX = [
    46,
    47,
    18,
    2,
    53,
    8,
    23,
    32,
    15,
    50,
    10,
    31,
    58,
    3,
    45,
    35,
    27,
    43,
    5,
    49,
    33,
    9,
    42,
    19,
    29,
    28,
    14,
    39,
    12,
    38,
    41,
    13,
    37,
    48,
    7,
    16,
    24,
    55,
    40,
    61,
    26,
    17,
    0,
    1,
    60,
    51,
    30,
    4,
    22,
    25,
    54,
    21,
    56,
    59,
    6,
    63,
    57,
    62,
    11,
    36,
    20,
    34,
    44,
    52,
]


def raw_get(path, params=None, *, cookies, signed=False, mixin=""):
    url = bili.API + path
    if params is not None:
        query = sign(params, mixin) if signed else urllib.parse.urlencode(params)
        url += "?" + query
    obj, _ = bili.request(url, cookies=cookies)
    return obj


def refresh_keys(cookies):
    obj = raw_get("/x/web-interface/nav", cookies=cookies)
    if not isinstance(obj, dict):
        raise bili.BiliError("nav 接口返回异常，无法提取 WBI 密钥")
    code = obj.get("code")
    data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
    if code == -101 or data.get("isLogin") is False:
        raise bili.BiliError(
            obj.get("message")
            or "登录已失效（code=-101），请重新运行: bili-groups login",
            code=-101,
            payload=obj,
        )
    w = data.get("wbi_img")
    if not isinstance(w, dict) or not w.get("img_url") or not w.get("sub_url"):
        raise bili.BiliError(f"nav 接口缺少 wbi_img 字段: code={code}")
    ik = w["img_url"].rsplit("/", 1)[1].split(".")[0]
    sk = w["sub_url"].rsplit("/", 1)[1].split(".")[0]
    raw_key = ik + sk
    if len(raw_key) < max(MIX) + 1:
        raise bili.BiliError("wbi_img 密钥长度异常")
    return "".join(raw_key[i] for i in MIX)[:32]


def sign(params, mixin, *, now=None):
    p = dict(params)
    p["wts"] = int(time.time() if now is None else now)
    clean = [
        (k, "".join(ch for ch in str(v) if ch not in "!'()*"))
        for k, v in sorted(p.items())
    ]
    q = urllib.parse.urlencode(clean, quote_via=urllib.parse.quote)
    w_rid = hashlib.md5((q + mixin).encode()).hexdigest()
    return f"{q}&w_rid={w_rid}"


def with_retry(fn, label, *, attempts=5, on_refresh=None, sleep_fn=time.sleep):
    for i in range(attempts):
        try:
            obj = fn()
            if not isinstance(obj, dict):
                return {"_err": "invalid_response"}
            code = obj.get("code")
            if code == 0:
                return obj.get("data") or {}
            if code == -101:
                raise bili.BiliError(
                    obj.get("message")
                    or "登录已失效（code=-101），请重新运行: bili-groups login",
                    code=-101,
                    payload=obj,
                )
            if code in bili.RISK_CODES:
                wait = 6 + i * 8
                if i + 1 < attempts:
                    print(f"[risk] {label} code={code} wait {wait}s", flush=True)
                    sleep_fn(wait)
                    if i == 2 and on_refresh is not None:
                        try:
                            on_refresh()
                        except bili.BiliError as re_err:
                            if re_err.code == -101:
                                raise
                            print(
                                f"[warn] {label} refresh WBI failed: {re_err}",
                                file=sys.stderr,
                                flush=True,
                            )
                else:
                    print(f"[risk] {label} code={code} exhausted", flush=True)
                continue
            return {"_code": code, "_msg": obj.get("message")}
        except bili.BiliError as e:
            if e.code == -101:
                raise
            if not e.is_retryable:
                print(f"[err] {label} {e}", flush=True)
                return {"_err": str(e), "_code": e.code, "_http": e.http_status}
            if e.is_risk:
                wait = 6 + i * 8
                if i + 1 < attempts:
                    print(f"[risk] {label} {e} wait {wait}s", flush=True)
                else:
                    print(f"[risk] {label} {e} exhausted", flush=True)
            else:
                wait = 3 + i * 4
                print(f"[err] {label} {e}", flush=True)
            if i + 1 < attempts:
                sleep_fn(wait)
                if e.is_risk and i == 2 and on_refresh is not None:
                    try:
                        on_refresh()
                    except bili.BiliError as re_err:
                        if re_err.code == -101:
                            raise
                        print(
                            f"[warn] {label} refresh WBI failed: {re_err}",
                            file=sys.stderr,
                            flush=True,
                        )
    return {"_err": "exhausted"}


def _is_ok_data(obj):
    return isinstance(obj, dict) and "_code" not in obj and "_err" not in obj


def extract_dynamic_texts(data, limit=12):
    dyn = []
    if not _is_ok_data(data):
        return dyn
    for it in (data.get("items") or [])[:limit]:
        if not isinstance(it, dict):
            continue
        modules = it.get("modules")
        if not isinstance(modules, dict):
            continue
        mod = modules.get("module_dynamic")
        if not isinstance(mod, dict):
            continue
        major = mod.get("major") if isinstance(mod.get("major"), dict) else {}
        opus = major.get("opus") if isinstance(major.get("opus"), dict) else {}
        opus_summary = (
            opus.get("summary") if isinstance(opus.get("summary"), dict) else {}
        )
        desc = mod.get("desc") if isinstance(mod.get("desc"), dict) else {}
        archive = major.get("archive") if isinstance(major.get("archive"), dict) else {}
        article = major.get("article") if isinstance(major.get("article"), dict) else {}
        txt = (
            (desc.get("text") or "")
            or (archive.get("title") or "")
            or (opus.get("title") or "")
            or (opus_summary.get("text") or "")
            or (article.get("title") or "")
        )
        if txt:
            dyn.append(bili.sanitize_tsv(txt)[:100])
    return dyn


def fetch_user(mid, *, cookies, get_mixin, on_refresh=None, sleep_fn=time.sleep):
    rel = with_retry(
        lambda: raw_get("/x/relation", {"fid": mid}, cookies=cookies),
        f"rel{mid}",
        sleep_fn=sleep_fn,
    )
    vids = with_retry(
        lambda: raw_get(
            "/x/space/wbi/arc/search",
            {"mid": mid, "ps": 20, "pn": 1, "order": "pubdate"},
            cookies=cookies,
            signed=True,
            mixin=get_mixin(),
        ),
        f"arc{mid}",
        on_refresh=on_refresh,
        sleep_fn=sleep_fn,
    )
    rel_ok = _is_ok_data(rel)
    vids_ok = _is_ok_data(vids)
    titles, total = [], 0
    if vids_ok:
        vl = (vids.get("list") or {}).get("vlist") or []
        titles = [
            bili.sanitize_tsv(v.get("title", "")) for v in vl if isinstance(v, dict)
        ][:20]
        total = (vids.get("page") or {}).get("count") or 0
    dyn = []
    dyn_ok = True
    if not titles:
        d = with_retry(
            lambda: raw_get(
                "/x/polymer/web-dynamic/v1/feed/space",
                {"host_mid": mid},
                cookies=cookies,
            ),
            f"dyn{mid}",
            sleep_fn=sleep_fn,
        )
        dyn_ok = _is_ok_data(d)
        dyn = extract_dynamic_texts(d, limit=12)
    tags = list(rel.get("tag") or []) if rel_ok else None
    special = rel.get("special") if rel_ok else None
    return {
        "mid": str(mid),
        "tags": tags,
        "special": special,
        "uploads": total,
        "titles": titles,
        "dyn": dyn,
        "mode": "full",
        "fetched": bool(rel_ok and vids_ok and dyn_ok),
    }


def fetch_dyn(mid, *, cookies, sleep_fn=time.sleep):
    rel = with_retry(
        lambda: raw_get("/x/relation", {"fid": mid}, cookies=cookies),
        f"rel{mid}",
        sleep_fn=sleep_fn,
    )
    d = with_retry(
        lambda: raw_get(
            "/x/polymer/web-dynamic/v1/feed/space",
            {"host_mid": mid},
            cookies=cookies,
        ),
        f"dyn{mid}",
        sleep_fn=sleep_fn,
    )
    rel_ok = _is_ok_data(rel)
    dyn_ok = _is_ok_data(d)
    dyn = extract_dynamic_texts(d, limit=20)
    tags = list(rel.get("tag") or []) if rel_ok else None
    special = rel.get("special") if rel_ok else None
    return {
        "mid": str(mid),
        "tags": tags,
        "special": special,
        "uploads": 0,
        "titles": [],
        "dyn": dyn,
        "mode": "dyn",
        "fetched": bool(rel_ok and dyn_ok),
    }


def is_cached_entry(prev, *, dyn_only):
    if not isinstance(prev, dict):
        return False
    has_tags = prev.get("tags") is not None
    if not has_tags:
        return False
    mode = prev.get("mode")
    if prev.get("titles"):
        return True
    if dyn_only:
        return bool(prev.get("fetched") or prev.get("dyn"))
    if mode == "dyn":
        return False
    if mode == "full":
        return bool(prev.get("fetched"))
    # Legacy cache entries without explicit "mode" (v1.0 or earlier draft)
    if "fetched" in prev:
        return False
    return bool(prev.get("dyn"))


def build_checkpoint_users(follows, results_by_mid):
    """Build ordered user list preserving previously fetched entries beyond current index."""
    ordered = []
    seen = set()
    for it in follows:
        mid = str(it["mid"])
        if mid in results_by_mid and mid not in seen:
            ordered.append(results_by_mid[mid])
            seen.add(mid)
    for mid, u in results_by_mid.items():
        if mid not in seen:
            ordered.append(u)
            seen.add(mid)
    return ordered


def _write_digest(digest_path, users, tag_names):
    lines = ["mid\tuname\t当前分组\t投稿数\tsign\t标题\n"]
    for u in users:
        raw_tags = u.get("tags")
        if raw_tags is None:
            g = "?"
        else:
            g = ",".join(tag_names.get(str(t), str(t)) for t in raw_tags) or "-"
        raw_titles = " | ".join((u.get("titles") or [])[:14])
        if not raw_titles:
            raw_titles = " ".join((u.get("dyn") or [])[:8])
        titles = bili.sanitize_tsv(raw_titles)
        sign = bili.sanitize_tsv(u.get("sign"))
        uname = bili.sanitize_tsv(u.get("uname"))
        lines.append(
            f"{u['mid']}\t{uname}\t{bili.sanitize_tsv(g)}\t{u.get('uploads', 0)}\t{sign}\t{titles}\n"
        )
    bili.atomic_write_text(digest_path, "".join(lines))


def run_fetch(data_dir, *, dyn_only=False, force=False, sleep_fn=time.sleep):
    data_dir = os.path.expanduser(data_dir)
    followings_path = os.path.join(data_dir, "followings.json")
    out_path = os.path.join(data_dir, "content.json")
    digest_path = os.path.join(data_dir, "digest.tsv")
    tag_names_path = os.path.join(data_dir, "tag_names.json")

    if not os.path.exists(followings_path):
        raise bili.BiliError(
            f"未找到关注列表缓存（{followings_path}），请先运行: bili-groups dump"
        )
    try:
        with open(followings_path, encoding="utf-8") as f:
            followings_doc = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        raise bili.BiliError(f"无法读取 {followings_path}: {e}") from e
    if not isinstance(followings_doc, dict) or not isinstance(
        followings_doc.get("list") if followings_doc.get("list") is not None else [],
        list,
    ):
        raise bili.BiliError(
            f"关注列表缓存格式无效（{followings_path}），请重新运行: bili-groups dump"
        )
    follows = followings_doc.get("list") or []

    cookies = bili.load_cookies()
    mixin_box = {"val": ""}
    if not dyn_only:
        mixin_box["val"] = refresh_keys(cookies)

    def _get_mixin():
        return mixin_box["val"]

    def _refresh_mixin():
        mixin_box["val"] = refresh_keys(cookies)

    results_by_mid = {}
    if not force and os.path.exists(out_path):
        try:
            with open(out_path, encoding="utf-8") as f:
                existing = json.load(f)
            raw_users = existing.get("users") if isinstance(existing, dict) else None
            if isinstance(raw_users, list):
                for u in raw_users:
                    if isinstance(u, dict) and "mid" in u:
                        results_by_mid[str(u["mid"])] = u
            else:
                print(
                    "[warn] 旧 content.json 格式异常，将重新拉取",
                    file=sys.stderr,
                    flush=True,
                )
        except (OSError, json.JSONDecodeError, TypeError) as e:
            print(
                f"[warn] 读取旧 content.json 失败，将重新拉取: {e}",
                file=sys.stderr,
                flush=True,
            )

    def _save_checkpoint():
        snapshot = build_checkpoint_users(follows, results_by_mid)
        bili.atomic_write_json(
            out_path,
            {"fetched_at": time.time(), "users": snapshot},
        )
        return snapshot

    t0 = time.time()
    fetched_new = 0
    interrupted = False
    try:
        for i, it in enumerate(follows, 1):
            if not isinstance(it, dict) or "mid" not in it:
                continue
            mid = str(it["mid"])
            prev = results_by_mid.get(mid)
            if not force and is_cached_entry(prev, dyn_only=dyn_only):
                prev["uname"] = str(
                    it.get("uname")
                    if it.get("uname") is not None
                    else (prev.get("uname") or "")
                )
                prev["sign"] = str(
                    it.get("sign")
                    if it.get("sign") is not None
                    else (prev.get("sign") or "")
                )
                continue

            if dyn_only:
                u = fetch_dyn(mid, cookies=cookies, sleep_fn=sleep_fn)
            else:
                u = fetch_user(
                    mid,
                    cookies=cookies,
                    get_mixin=_get_mixin,
                    on_refresh=_refresh_mixin,
                    sleep_fn=sleep_fn,
                )
            u["uname"] = str(it.get("uname") or "")
            u["sign"] = str(it.get("sign") or "")
            results_by_mid[mid] = u
            fetched_new += 1
            print(
                f"[{i:3d}/{len(follows)}] {mid} {u['uname'][:16]:<16} "
                f"v={len(u['titles'])} d={len(u['dyn'])} tags={u['tags']} "
                f"({time.time() - t0:.0f}s)",
                flush=True,
            )
            if fetched_new % 25 == 0:
                _save_checkpoint()
            if i < len(follows):
                base_wait = 1.4 if dyn_only else 0.45
                sleep_fn(base_wait + random.random() * 0.3)
    except KeyboardInterrupt:
        interrupted = True
        print("\n[interrupted] 正在保存已完成进度...", file=sys.stderr, flush=True)
    except bili.BiliError:
        if fetched_new > 0:
            saved = _save_checkpoint()
            print(
                f"[saved] 中途出错，已保存进度至 {out_path} ({len(saved)} users)",
                file=sys.stderr,
                flush=True,
            )
        raise

    users = _save_checkpoint()
    if interrupted:
        print(f"[saved] {out_path} ({len(users)} users)", file=sys.stderr, flush=True)
        raise SystemExit(130)

    tag_names = {}
    try:
        tags = bili.api_get("/x/relation/tags", cookies=cookies) or []
        if isinstance(tags, list):
            tag_names = {
                str(t["tagid"]): str(t["name"])
                for t in tags
                if isinstance(t, dict) and "tagid" in t and "name" in t
            }
            bili.atomic_write_json(tag_names_path, tag_names, indent=1)
    except bili.BiliError as e:
        if os.path.exists(tag_names_path):
            try:
                with open(tag_names_path, encoding="utf-8") as f:
                    cached_tn = json.load(f)
                if isinstance(cached_tn, dict):
                    tag_names = {str(k): str(v) for k, v in cached_tn.items()}
            except (OSError, json.JSONDecodeError):
                pass
        print(
            f"[warn] 拉取分组名失败，将使用缓存或 tagid 显示: {e}",
            file=sys.stderr,
            flush=True,
        )

    _write_digest(digest_path, users, tag_names)
    incomplete = sum(1 for u in users if not u.get("fetched"))
    print(
        f"[done] {out_path} {digest_path} "
        f"(total={len(users)} fetched_new={fetched_new} incomplete={incomplete})",
        flush=True,
    )
    return {
        "content": out_path,
        "digest": digest_path,
        "count": len(users),
        "fetched_new": fetched_new,
        "incomplete": incomplete,
    }


def main(argv=None):
    p = argparse.ArgumentParser(
        prog="bili-groups fetch-content",
        description="拉取关注对象的近期投稿标题/动态及当前分组标签，生成 content.json 与 digest.tsv",
    )
    p.add_argument(
        "--dyn-only",
        action="store_true",
        help="只拉取动态（不调用 WBI 投稿搜索，风控更少）",
    )
    p.add_argument(
        "--force",
        action="store_true",
        help="忽略已有 content.json 缓存，全部重新拉取",
    )
    p.add_argument(
        "--data-dir",
        default=None,
        help="覆盖数据目录（默认走 BILI_GROUPS_DATA 或 ~/.bili-groups/data）",
    )
    args = p.parse_args(argv)
    try:
        run_fetch(
            args.data_dir or bili.get_data_dir(),
            dyn_only=args.dyn_only,
            force=args.force,
        )
    except (bili.BiliError, ValueError, TypeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
