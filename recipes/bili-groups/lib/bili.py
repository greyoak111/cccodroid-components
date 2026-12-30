"""Bilibili follow-group driver — QR login + relation APIs.

login                扫码登录，cookie 存 ~/.bili_cookies.json (0600)
whoami               确认登录态，打印 mid / uname / isLogin
dump --out-dir DIR   拉全部关注 -> followings.json / followings.tsv
tags                 列出现有分组
tag-create NAME      新建分组
tag-assign TAGIDS --mids 1,2,3 | --mids-file FILE   批量设置分组
api GET|POST PATH k=v...                            裸调接口（调试用）
selftest             离线自检（不联网、不读凭据、不改用户文件）
version              打印版本号

要点：/x/relation/tags/addUsers 是“设置”语义，会整体替换该用户的组；
      需要同时放进多个分组时，传逗号分隔的多个 tagid（如 123,456）。
"""

import argparse
import contextlib
import gzip
import http.client
import io
import json
import os
import re
import secrets
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib

VERSION = "1.1.0"
UA = (
    "Mozilla/5.0 (Linux; Android 17) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Mobile Safari/537.36"
)
DEFAULT_COOKIE_PATH = "~/.bili_cookies.json"
DEFAULT_DATA_DIR = "~/.bili-groups/data"
COOKIE_PATH = None  # 若调用方显式赋值（如测试或旧脚本），优先使用
API = "https://api.bilibili.com"

RISK_CODES = frozenset((-352, -412, -509, -799))
RISK_HTTP_STATUSES = frozenset((412, 429))
NON_RETRYABLE_CODES = frozenset((-400, -101, -111, 22101, 22104, 22106, 22108))
_INT_RE = re.compile(r"^-?\d+$")
_POS_INT_RE = re.compile(r"^[1-9]\d*$")


class BiliError(RuntimeError):
    """Structured error raised by bili library functions."""

    def __init__(self, message, *, code=None, http_status=None, payload=None):
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.payload = payload

    @property
    def is_risk(self):
        return (self.code in RISK_CODES) or (self.http_status in RISK_HTTP_STATUSES)

    @property
    def is_retryable(self):
        if self.is_risk:
            return True
        if self.http_status is not None and self.http_status >= 500:
            return True
        if self.code in NON_RETRYABLE_CODES:
            return False
        return self.code is None and self.http_status is None


def get_cookie_path():
    raw = COOKIE_PATH or os.environ.get("BILI_COOKIE") or DEFAULT_COOKIE_PATH
    return os.path.expanduser(raw)


def get_data_dir():
    raw = os.environ.get("BILI_GROUPS_DATA") or DEFAULT_DATA_DIR
    return os.path.expanduser(raw)


def sanitize_tsv(value):
    if value is None:
        return ""
    return str(value).replace("\t", " ").replace("\r", " ").replace("\n", " ")


def atomic_write_text(path, text, *, mode=None):
    target = os.path.abspath(os.path.expanduser(path))
    parent = os.path.dirname(target)
    if parent:
        os.makedirs(parent, exist_ok=True)
    open_mode = 0o600 if mode is None else mode
    tmp = None
    for _ in range(16):
        candidate = os.path.join(
            parent,
            f".{os.path.basename(target)}.tmp.{os.getpid()}.{secrets.token_hex(4)}",
        )
        try:
            fd = os.open(
                candidate,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                open_mode,
            )
            tmp = candidate
            break
        except FileExistsError:
            continue
    if tmp is None:
        raise BiliError(f"无法创建临时文件写入: {target}")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
            f.flush()
            os.fsync(f.fileno())
        if mode is not None:
            os.chmod(tmp, mode)
        os.replace(tmp, target)
    except Exception:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise


def atomic_write_json(path, obj, *, indent=None, mode=None):
    text = json.dumps(obj, ensure_ascii=False, indent=indent)
    atomic_write_text(path, text, mode=mode)


def load_cookies():
    path = get_cookie_path()
    if not os.path.exists(path):
        raise BiliError("未登录，请先在终端运行: bili-groups login")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except json.JSONDecodeError as e:
        raise BiliError(
            f"Cookie 文件 JSON 损坏（{path}）: {e.msg}，请重新运行: bili-groups login"
        ) from e
    except OSError as e:
        raise BiliError(f"无法读取 Cookie 文件（{path}）: {e}") from e
    if not isinstance(data, dict):
        raise BiliError(f"Cookie 文件格式无效（{path}），请重新运行: bili-groups login")
    return data


def save_cookies(cookies):
    # cccodroid：一开始就以 0600 原子写入，不留 0644 窗口，中断也不损坏旧凭据
    atomic_write_json(get_cookie_path(), cookies, mode=0o600)


def _referer(cookies=None):
    if isinstance(cookies, dict):
        mid = cookies.get("DedeUserID")
        if mid:
            return f"https://space.bilibili.com/{mid}/fans/follow"
    return "https://space.bilibili.com/"


def _decode_body(raw_bytes, headers, *, strict_gzip=True):
    enc = ""
    if headers is not None:
        enc = (headers.get("Content-Encoding") or "").lower()
    if "gzip" in enc and raw_bytes:
        try:
            raw_bytes = gzip.decompress(raw_bytes)
        except (OSError, EOFError, zlib.error) as e:
            if strict_gzip:
                raise BiliError(f"gzip 响应解压失败: {e}") from e
    return raw_bytes.decode("utf-8", "replace")


# cccodroid 配方检查说明：这里的 urlopen 只调 B 站 JSON 接口（api / passport），不下载文件，没有需要核 sha256 的产物
def request(url, data=None, cookies=None, timeout=20):
    headers = {
        "User-Agent": UA,
        "Referer": _referer(cookies),
        "Origin": "https://space.bilibili.com",
        "Accept": "application/json, text/plain, */*",
        "Accept-Encoding": "gzip, identity",
    }
    if cookies:
        headers["Cookie"] = "; ".join(
            f"{k}={v}" for k, v in cookies.items() if v is not None
        )
    body = urllib.parse.urlencode(data).encode() if data is not None else None
    if body is not None:
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = _decode_body(r.read(), r.headers, strict_gzip=True)
            setcookies = r.headers.get_all("Set-Cookie") or []
    except urllib.error.HTTPError as e:
        try:
            err_raw = _decode_body(e.read(), e.headers, strict_gzip=False)
        except (OSError, http.client.HTTPException):
            err_raw = ""
        finally:
            e.close()
        err_obj = None
        if err_raw:
            try:
                parsed = json.loads(err_raw)
                if isinstance(parsed, dict):
                    err_obj = parsed
            except json.JSONDecodeError:
                err_obj = None
        err_code = err_obj.get("code") if err_obj else None
        if e.code in RISK_HTTP_STATUSES or err_code in RISK_CODES:
            detail = (
                json.dumps(err_obj, ensure_ascii=False) if err_obj else err_raw[:200]
            )
            raise BiliError(
                f"触发 B 站风控（HTTP {e.code}），请暂停一段时间后再试: {detail}",
                code=err_code,
                http_status=e.code,
                payload=err_obj,
            ) from e
        detail = (
            json.dumps(err_obj, ensure_ascii=False)
            if err_obj
            else (err_raw[:200] or str(e.reason))
        )
        raise BiliError(
            f"HTTP {e.code}: {detail}",
            code=err_code,
            http_status=e.code,
            payload=err_obj,
        ) from e
    except (
        urllib.error.URLError,
        http.client.HTTPException,
        TimeoutError,
        OSError,
    ) as e:
        raise BiliError(f"网络请求失败: {e}") from e
    try:
        return json.loads(raw), setcookies
    except json.JSONDecodeError as e:
        raise BiliError(f"非 JSON 响应: {raw[:300]}") from e


def _normalize_api_path(path):
    p = str(path or "").strip()
    if not p:
        raise ValueError("接口路径不能为空")
    if p.startswith(("http://", "https://")):
        raise ValueError("api 路径请传相对路径（如 /x/relation/tags），不要传完整 URL")
    if not p.startswith("/"):
        p = "/" + p
    return p


def api_get(path, params=None, *, cookies=None, timeout=20):
    norm_path = _normalize_api_path(path)
    url = API + norm_path
    if params:
        sep = "&" if "?" in norm_path else "?"
        url += sep + urllib.parse.urlencode(params)
    ck = load_cookies() if cookies is None else cookies
    obj, _ = request(url, cookies=ck, timeout=timeout)
    if not isinstance(obj, dict):
        raise BiliError(f"异常响应结构: {str(obj)[:200]}")
    if obj.get("code") != 0:
        raise BiliError(
            json.dumps(obj, ensure_ascii=False),
            code=obj.get("code"),
            payload=obj,
        )
    return obj.get("data")


def api_post(path, params=None, *, cookies=None, timeout=20):
    norm_path = _normalize_api_path(path)
    ck = load_cookies() if cookies is None else cookies
    csrf = str(ck.get("bili_jct") or "").strip()
    if not csrf:
        raise BiliError(
            "Cookie 缺少 bili_jct（CSRF 令牌），请重新运行: bili-groups login"
        )
    data = dict(params or {})
    data["csrf"] = csrf
    obj, _ = request(API + norm_path, data=data, cookies=ck, timeout=timeout)
    if not isinstance(obj, dict):
        raise BiliError(f"异常响应结构: {str(obj)[:200]}")
    if obj.get("code") != 0:
        raise BiliError(
            json.dumps(obj, ensure_ascii=False),
            code=obj.get("code"),
            payload=obj,
        )
    return obj.get("data")


def get_login_status(*, timeout=20):
    path = get_cookie_path()
    if not os.path.exists(path):
        return {
            "mid": None,
            "uname": None,
            "isLogin": False,
            "reason": "未登录，请先在终端运行 bili-groups login",
        }
    ck = load_cookies()
    obj, _ = request(API + "/x/web-interface/nav", cookies=ck, timeout=timeout)
    if not isinstance(obj, dict):
        raise BiliError(f"异常响应结构: {str(obj)[:200]}")
    code = obj.get("code")
    data = obj.get("data") if isinstance(obj.get("data"), dict) else {}
    if code == 0 and data.get("isLogin"):
        return {
            "mid": data.get("mid"),
            "uname": data.get("uname"),
            "isLogin": True,
        }
    if code == -101 or data.get("isLogin") is False:
        return {
            "mid": None,
            "uname": None,
            "isLogin": False,
            "reason": obj.get("message") or "登录已失效，请重新运行 bili-groups login",
        }
    raise BiliError(
        json.dumps(obj, ensure_ascii=False),
        code=code,
        payload=obj,
    )


def parse_fids(raw):
    if raw is None:
        return []
    if isinstance(raw, bool):
        raise TypeError("fids 必须是用户 mid 列表或逗号分隔字符串")
    if isinstance(raw, str):
        tokens = [x for x in re.split(r"[\s,]+", raw.strip()) if x]
    elif isinstance(raw, (list, tuple)):
        tokens = []
        for item in raw:
            if isinstance(item, bool) or not isinstance(item, (int, str)):
                raise TypeError(f"无效的用户 mid: {item!r}")
            s = str(item).strip()
            if s:
                tokens.append(s)
    else:
        raise TypeError("fids 必须是用户 mid 列表或逗号分隔字符串")
    seen = set()
    result = []
    for tok in tokens:
        if not _POS_INT_RE.match(tok):
            raise ValueError(f"无效的用户 mid（应为正整数）: {tok!r}")
        if tok not in seen:
            seen.add(tok)
            result.append(tok)
    return result


def parse_tagids(raw):
    if raw is None:
        return []
    if isinstance(raw, bool):
        raise TypeError("tagid 不能是布尔值")
    if isinstance(raw, int):
        tokens = [str(raw)]
    elif isinstance(raw, str):
        tokens = [x for x in re.split(r"[\s,]+", raw.strip()) if x]
    elif isinstance(raw, (list, tuple)):
        tokens = []
        for item in raw:
            if isinstance(item, bool):
                raise TypeError(f"无效的分组 tagid: {item!r}")
            if isinstance(item, int):
                tokens.append(str(item))
            elif isinstance(item, str):
                tokens.extend(x for x in re.split(r"[\s,]+", item.strip()) if x)
            else:
                raise TypeError(f"无效的分组 tagid: {item!r}")
    else:
        raise TypeError("tagid/tagids 必须是整数、列表或逗号分隔字符串")
    seen = set()
    result = []
    for tok in tokens:
        if not _INT_RE.match(tok):
            raise ValueError(f"无效的分组 tagid（应为整数）: {tok!r}")
        canon = str(int(tok))
        if canon not in seen:
            seen.add(canon)
            result.append(canon)
    return result


def resolve_tagids(*, tagid=None, tagids=None, group=None, groups=None, tags=None):
    has_ids = tagid is not None or tagids is not None
    has_names = group is not None or groups is not None
    if has_ids and has_names:
        raise ValueError("tagid/tagids 与 group/groups 请二选一，不要同时传入")
    if not has_ids and not has_names:
        raise ValueError("必须提供 group/groups 或 tagid/tagids")

    if has_ids:
        combined = []
        if tagid is not None:
            combined.extend(parse_tagids(tagid))
        if tagids is not None:
            combined.extend(parse_tagids(tagids))
        dedup = list(dict.fromkeys(combined))
        if not dedup:
            raise ValueError("tagid/tagids 不能为空")
        return dedup, []

    names = []
    if group is not None:
        if not isinstance(group, str):
            raise TypeError("group 必须是字符串")
        g = group.strip()
        if g:
            names.append(g)
    if groups is not None:
        if isinstance(groups, str):
            g = groups.strip()
            if g:
                names.append(g)
        elif isinstance(groups, (list, tuple)):
            for item in groups:
                if not isinstance(item, str):
                    raise TypeError(f"无效的分组名称: {item!r}")
                g = item.strip()
                if g:
                    names.append(g)
        else:
            raise TypeError("groups 必须是分组名称列表")
    names = list(dict.fromkeys(names))
    if not names:
        raise ValueError("分组名称不能为空")

    tag_list = api_get("/x/relation/tags") if tags is None else tags
    if not isinstance(tag_list, list):
        tag_list = []
    mapping = {
        t["name"]: str(t["tagid"])
        for t in tag_list
        if isinstance(t, dict) and "name" in t and "tagid" in t
    }
    missing = [n for n in names if n not in mapping]
    if missing:
        avail = ",".join(mapping)
        raise ValueError(f"没有这个分组: {','.join(missing)}；现有: {avail}")
    resolved_ids = list(dict.fromkeys(mapping[n] for n in names))
    return resolved_ids, names


def dump_followings(out_dir=None, *, sleep=0.6, progress_cb=None):
    status = get_login_status()
    if not status.get("isLogin") or not status.get("mid"):
        raise BiliError(
            status.get("reason") or "登录已失效，请重新运行 bili-groups login"
        )
    mid = status["mid"]
    ck = load_cookies()
    out = os.path.expanduser(out_dir) if out_dir else get_data_dir()
    os.makedirs(out, exist_ok=True)

    items = []
    seen = set()
    known_total = 0
    pn = 1
    ps = 50
    while True:
        raw_d = api_get(
            "/x/relation/followings",
            {
                "vmid": mid,
                "pn": pn,
                "ps": ps,
                "order": "desc",
                "order_type": "attention",
            },
            cookies=ck,
        )
        d = raw_d if isinstance(raw_d, dict) else {}
        raw_lst = d.get("list")
        lst = raw_lst if isinstance(raw_lst, list) else []
        api_total = d.get("total")
        if (
            isinstance(api_total, int)
            and not isinstance(api_total, bool)
            and api_total > 0
        ):
            known_total = api_total
        added = 0
        for it in lst:
            if not isinstance(it, dict):
                continue
            key = it.get("mid")
            if key is not None:
                skey = str(key)
                if skey in seen:
                    continue
                seen.add(skey)
            items.append(it)
            added += 1
        display_total = max(known_total, len(items))
        if progress_cb is not None:
            progress_cb(pn, len(lst), len(items), display_total)
        max_pages = max(200, (display_total // ps) + 20)
        if (
            not lst
            or added == 0
            or (known_total > 0 and len(items) >= known_total)
            or pn >= max_pages
        ):
            break
        pn += 1
        if sleep > 0:
            time.sleep(sleep)

    raw_path = os.path.join(out, "followings.json")
    atomic_write_json(
        raw_path,
        {"mid": mid, "total": len(items), "list": items},
        indent=1,
    )
    tsv_path = os.path.join(out, "followings.tsv")
    lines = ["mid\tuname\ttag\tmtime\tsign\n"]
    for it in items:
        tags = it.get("tag") or []
        tag = ",".join(str(t) for t in tags) if isinstance(tags, list) else str(tags)
        sign = sanitize_tsv(it.get("sign"))
        uname = sanitize_tsv(it.get("uname"))
        lines.append(
            f"{it.get('mid')}\t{uname}\t{sanitize_tsv(tag)}\t{it.get('mtime')}\t{sign}\n"
        )
    atomic_write_text(tsv_path, "".join(lines))
    return {
        "ok": True,
        "mid": mid,
        "count": len(items),
        "json": raw_path,
        "tsv": tsv_path,
    }


def assign_users(
    fids,
    tagids,
    *,
    chunk_size=30,
    sleep=0.8,
    retries=1,
    cookies=None,
    progress_cb=None,
    retry_cb=None,
    sleep_fn=time.sleep,
):
    clean_fids = parse_fids(fids)
    if not clean_fids:
        raise ValueError("fids 不能为空")
    clean_tagids = parse_tagids(tagids)
    if not clean_tagids:
        raise ValueError("tagids 不能为空")
    if chunk_size <= 0:
        raise ValueError("chunk_size 必须是正整数")
    if retries <= 0:
        raise ValueError("retries 必须是正整数")

    ck = load_cookies() if cookies is None else cookies
    if not str(ck.get("bili_jct") or "").strip():
        raise BiliError(
            "Cookie 缺少 bili_jct（CSRF 令牌），请重新运行: bili-groups login"
        )

    tagids_str = ",".join(clean_tagids)
    moved = 0
    failed = []
    errors = []

    for i in range(0, len(clean_fids), chunk_size):
        chunk = clean_fids[i : i + chunk_size]
        chunk_ok = False
        last_err = None
        for attempt in range(retries):
            try:
                api_post(
                    "/x/relation/tags/addUsers",
                    {"fids": ",".join(chunk), "tagids": tagids_str},
                    cookies=ck,
                )
                chunk_ok = True
                break
            except BiliError as e:
                last_err = e
                if attempt + 1 < retries and e.is_retryable:
                    wait = 4 + attempt * 5
                    if retry_cb is not None:
                        retry_cb(attempt + 1, i, e, wait)
                    if wait > 0:
                        sleep_fn(wait)
                else:
                    break
        if chunk_ok:
            moved += len(chunk)
        else:
            failed.extend(chunk)
            errors.append({"offset": i, "count": len(chunk), "error": str(last_err)})
        if progress_cb is not None:
            progress_cb(
                moved, len(clean_fids), chunk, last_err if not chunk_ok else None
            )
        if i + chunk_size < len(clean_fids) and sleep > 0:
            sleep_fn(sleep)

    tagid_compat = int(clean_tagids[0]) if len(clean_tagids) == 1 else tagids_str
    result = {
        "ok": not failed,
        "moved": moved,
        "failed": failed,
        "tagid": tagid_compat,
        "tagids": clean_tagids,
    }
    if errors:
        result["errors"] = errors
    return result


def _parse_query_raw(query):
    """Parse query string preserving literal '+' (without unquote_plus corruption)."""
    out = {}
    if not isinstance(query, str) or not query:
        return out
    for part in query.split("&"):
        if "=" not in part:
            continue
        k, _, v = part.partition("=")
        k = urllib.parse.unquote(k).strip()
        v = urllib.parse.unquote(v).strip()
        if k and v and k not in out:
            out[k] = v
    return out


def cmd_login(args):
    if args.timeout <= 0:
        raise ValueError("timeout 必须是正整数")
    try:
        import segno
    except ImportError as e:
        raise BiliError("缺少 segno，请重装 bili-groups 组件或安装 segno") from e

    gen, _ = request(
        "https://passport.bilibili.com/x/passport-login/web/qrcode/generate"
    )
    if not isinstance(gen, dict) or gen.get("code") != 0:
        raise BiliError(f"生成登录二维码失败: {gen}")
    data = gen.get("data") or {}
    key = data.get("qrcode_key")
    url = data.get("url")
    if not key or not url:
        raise BiliError(f"二维码接口缺少必要字段: {gen}")

    qr_out = os.path.abspath(os.path.expanduser(args.qr_out))
    qr_parent = os.path.dirname(qr_out)
    if qr_parent:
        os.makedirs(qr_parent, exist_ok=True)
    segno.make(url).save(qr_out, scale=10, border=4)
    print(
        json.dumps({"qr": qr_out, "expires_in_s": 180}, ensure_ascii=False),
        flush=True,
    )
    print(
        "[*] 手机 B 站 -> 扫一扫 -> 相册，选这张二维码图片；"
        "或用另一台设备扫描屏幕上的图",
        flush=True,
    )

    deadline = time.time() + args.timeout
    last = object()
    consecutive_errors = 0
    while time.time() < deadline:
        try:
            poll, setcookies = request(
                "https://passport.bilibili.com/x/passport-login/web/qrcode/poll"
                "?qrcode_key=" + urllib.parse.quote(key),
                cookies={},
            )
            if not isinstance(poll, dict) or poll.get("code") != 0:
                raise BiliError(
                    f"轮询接口返回异常: {json.dumps(poll, ensure_ascii=False) if isinstance(poll, dict) else str(poll)[:200]}",
                    code=poll.get("code") if isinstance(poll, dict) else None,
                )
            consecutive_errors = 0
        except BiliError as e:
            consecutive_errors += 1
            print(
                f"[poll-err] {consecutive_errors}/5: {e}",
                file=sys.stderr,
                flush=True,
            )
            if consecutive_errors >= 5:
                raise BiliError(f"轮询登录状态连续失败: {e}") from e
            time.sleep(2)
            continue

        d = poll.get("data") if isinstance(poll.get("data"), dict) else {}
        state = d.get("code")
        if state != last:
            print(f"[poll] code={state} {d.get('message', '')}", flush=True)
            last = state
        if state == 0:
            cookies = {}
            for sc in setcookies:
                part = sc.split(";", 1)[0]
                if "=" in part:
                    k, v = part.split("=", 1)
                    k = k.strip()
                    v = v.strip()
                    if k and v:
                        cookies[k] = v
            cb_url = d.get("url") if isinstance(d.get("url"), str) else ""
            qs = _parse_query_raw(urllib.parse.urlparse(cb_url).query)
            for k in (
                "SESSDATA",
                "bili_jct",
                "DedeUserID",
                "DedeUserID__ckMd5",
                "sid",
            ):
                if qs.get(k) and not cookies.get(k):
                    cookies[k] = qs[k]
            if "SESSDATA" not in cookies:
                # cccodroid：不把 cookie 值打出来
                raise BiliError(
                    "登录成功但没拿到 SESSDATA，拿到的字段: "
                    + ",".join(sorted(cookies))
                )
            save_cookies(cookies)
            print(
                json.dumps(
                    {"ok": True, "DedeUserID": cookies.get("DedeUserID")},
                    ensure_ascii=False,
                ),
                flush=True,
            )
            return
        if state == 86038:
            raise BiliError("QR EXPIRED —— 二维码已过期，请重新运行 bili-groups login")
        time.sleep(2)
    raise BiliError("QR TIMEOUT —— 扫码超时，请重新运行 bili-groups login")


def cmd_whoami(args):
    status = get_login_status()
    print(json.dumps(status, ensure_ascii=False))
    if not status.get("isLogin"):
        raise SystemExit(1)


def cmd_dump(args):
    if args.sleep < 0:
        raise ValueError("sleep 不能为负数")

    def _on_page(pn, count, acc, total):
        print(
            f"[followings] page {pn}: +{count} -> {acc}/{total}",
            flush=True,
        )

    res = dump_followings(
        args.out_dir,
        sleep=args.sleep,
        progress_cb=_on_page,
    )
    print(
        json.dumps(
            {
                "ok": True,
                "count": res["count"],
                "json": res["json"],
                "tsv": res["tsv"],
            },
            ensure_ascii=False,
        )
    )


def cmd_tags(args):
    tags = api_get("/x/relation/tags")
    print(json.dumps(tags, ensure_ascii=False, indent=1))


def cmd_tag_create(args):
    name = (args.name or "").strip()
    if not name:
        raise ValueError("分组名称不能为空")
    d = api_post("/x/relation/tag/create", {"tag": name})
    print(json.dumps({"ok": True, "name": name, "data": d}, ensure_ascii=False))


def cmd_tag_assign(args):
    raw_parts = []
    if args.mids:
        raw_parts.append(args.mids)
    if args.mids_file:
        try:
            with open(os.path.expanduser(args.mids_file), encoding="utf-8") as f:
                raw_parts.append(f.read())
        except OSError as e:
            raise BiliError(f"无法读取 mids 文件: {e}") from e
    fids = parse_fids(" ".join(raw_parts))
    if not fids:
        raise ValueError("需要 --mids 或 --mids-file")

    def _on_progress(moved, total, chunk, err):
        if err is None:
            print(f"[set] {moved}/{total}", flush=True)
        else:
            print(f"[fail] +{len(chunk)} failed: {err}", file=sys.stderr, flush=True)

    def _on_retry(attempt, offset, err, wait):
        print(
            f"[retry {attempt}] @{offset} {err} (wait {wait}s)",
            file=sys.stderr,
            flush=True,
        )

    res = assign_users(
        fids,
        args.tagids,
        retries=args.retries,
        progress_cb=_on_progress,
        retry_cb=_on_retry,
    )
    print(json.dumps(res, ensure_ascii=False))
    if not res["ok"]:
        raise SystemExit(1)


def cmd_api(args):
    method = (args.method or "").upper()
    if method not in ("GET", "POST"):
        raise ValueError(f"不支持的 HTTP 方法: {args.method!r}（仅支持 GET / POST）")
    kv = {}
    for pair in args.pairs:
        if "=" not in pair:
            raise ValueError(f"参数必须是 key=value 格式: {pair!r}")
        k, _, v = pair.partition("=")
        if not k:
            raise ValueError(f"参数名不能为空: {pair!r}")
        kv[k] = v
    d = api_post(args.path, kv) if method == "POST" else api_get(args.path, kv)
    print(json.dumps(d, ensure_ascii=False, indent=1))


def cmd_version(args):
    print(f"bili-groups {VERSION}")


def cmd_selftest(args):
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    py_ver = (
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    )

    mod_names = (
        "bili",
        "bili_mcp",
        "fetch_content",
        "apply_changes",
        "digest_view",
        "review_view",
    )
    mod_ok = True
    try:
        for name in mod_names:
            __import__(name)
    except (ImportError, SyntaxError, OSError, RuntimeError, ValueError) as e:
        mod_ok = False
        print(f"[selftest] 模块加载失败: {e}", file=sys.stderr)

    segno_ver = "MISSING"
    try:
        import segno

        buf = io.BytesIO()
        segno.make("https://example.com").save(buf, kind="png")
        if buf.getvalue()[:8] != b"\x89PNG\r\n\x1a\n":
            raise RuntimeError("PNG 头校验失败")
        segno_ver = getattr(segno, "__version__", "OK")
    except (ImportError, OSError, RuntimeError, ValueError) as e:
        segno_ver = "FAIL"
        print(f"[selftest] segno 检查失败: {e}", file=sys.stderr)

    mcp_ok = False
    try:
        env = dict(os.environ)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env["BILI_COOKIE"] = os.path.join(here, "__selftest_nonexistent_cookie__.json")
        env["BILI_GROUPS_DATA"] = os.path.join(here, "__selftest_nonexistent_data__")
        reqs = (
            "\n".join(
                [
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "initialize",
                            "params": {"protocolVersion": "2024-11-05"},
                        }
                    ),
                    json.dumps(
                        {"jsonrpc": "2.0", "method": "notifications/initialized"}
                    ),
                    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
                    json.dumps({"jsonrpc": "2.0", "id": 3, "method": "tools/list"}),
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 4,
                            "method": "tools/call",
                            "params": {"name": "bili_status", "arguments": {}},
                        }
                    ),
                ]
            )
            + "\n"
        )
        proc = subprocess.run(
            [sys.executable, "-B", os.path.join(here, "bili_mcp.py")],
            input=reqs,
            capture_output=True,
            text=True,
            timeout=10,
            env=env,
            check=False,
        )
        if proc.returncode != 0:
            raise RuntimeError(
                f"bili_mcp 退出码 {proc.returncode}: {proc.stderr.strip()}"
            )
        lines = [ln for ln in proc.stdout.splitlines() if ln.strip()]
        if len(lines) != 4:
            raise RuntimeError(f"期望 4 条 JSON-RPC 响应，实际 {len(lines)} 条")
        r1, r2, r3, r4 = (json.loads(ln) for ln in lines)
        tools = ((r3.get("result") or {}).get("tools")) or []
        st_res = r4.get("result") or {}
        st_text = ((st_res.get("content") or [{}])[0]).get("text", "{}")
        st_body = json.loads(st_text)
        if (
            r1.get("id") == 1
            and r2.get("id") == 2
            and r3.get("id") == 3
            and r4.get("id") == 4
            and len(tools) >= 7
            and st_res.get("isError") is False
            and st_body.get("isLogin") is False
        ):
            mcp_ok = True
        else:
            raise RuntimeError(f"MCP 握手响应异常: {lines}")
    except (
        OSError,
        RuntimeError,
        ValueError,
        json.JSONDecodeError,
        subprocess.SubprocessError,
    ) as e:
        print(f"[selftest] MCP 握手检查失败: {e}", file=sys.stderr)

    passed = mod_ok and segno_ver not in ("MISSING", "FAIL") and mcp_ok
    summary = (
        f"===== 总结 ===== python={py_ver} "
        f"modules={'OK' if mod_ok else 'FAIL'} "
        f"segno={segno_ver} "
        f"mcp={'OK' if mcp_ok else 'FAIL'} "
        f"selftest={'PASS' if passed else 'FAIL'}"
    )
    print(summary, flush=True)
    if not passed:
        raise SystemExit(1)


def main(argv=None):
    p = argparse.ArgumentParser(prog="bili-groups")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("login", help="扫码登录并保存 Cookie（0600）")
    s.add_argument("--qr-out", required=True)
    s.add_argument("--timeout", type=int, default=290)
    s.set_defaults(func=cmd_login)

    s = sub.add_parser("whoami", help="检查登录状态")
    s.set_defaults(func=cmd_whoami)

    s = sub.add_parser("dump", help="拉取全部关注列表到本地缓存")
    s.add_argument("--out-dir", default=None)
    s.add_argument("--sleep", type=float, default=0.6)
    s.set_defaults(func=cmd_dump)

    s = sub.add_parser("tags", help="列出全部关注分组")
    s.set_defaults(func=cmd_tags)

    s = sub.add_parser("tag-create", help="新建关注分组")
    s.add_argument("name")
    s.set_defaults(func=cmd_tag_create)

    s = sub.add_parser(
        "tag-assign", help="批量设置关注分组（替换语义，支持逗号分隔多个 tagid）"
    )
    s.add_argument("tagids")
    s.add_argument("--mids", default="")
    s.add_argument("--mids-file", default="")
    s.add_argument("--retries", type=int, default=2)
    s.set_defaults(func=cmd_tag_assign)

    s = sub.add_parser("api", help="裸调 B 站 API（调试用）")
    s.add_argument("method")
    s.add_argument("path")
    s.add_argument("pairs", nargs="*")
    s.set_defaults(func=cmd_api)

    s = sub.add_parser("selftest", help="离线自检（不联网、不改用户文件）")
    s.set_defaults(func=cmd_selftest)

    s = sub.add_parser("version", help="打印版本号")
    s.set_defaults(func=cmd_version)

    args = p.parse_args(argv)
    try:
        args.func(args)
    except KeyboardInterrupt:
        print("\n已取消", file=sys.stderr)
        raise SystemExit(130) from None
    except (BiliError, ValueError, TypeError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
