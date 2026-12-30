"""bili MCP server — Bilibili follow-group tools over stdio JSON-RPC.

Zero dependencies. Reuses bili.py for cookies + HTTP.
stdout carries only JSON-RPC lines; all logs go to stderr.
"""

import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)
import bili

DATA_DIR = None  # 若调用方显式赋值（如测试），优先使用；否则走 BILI_GROUPS_DATA


def _data_dir():
    if DATA_DIR:
        return os.path.expanduser(DATA_DIR)
    return bili.get_data_dir()


def log(*args):
    print(*args, file=sys.stderr, flush=True)


def send(obj):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def text_result(text, is_error=False):
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def tool_status(args):
    status = bili.get_login_status()
    return text_result(json.dumps(status, ensure_ascii=False))


def tool_list_groups(args):
    tags = bili.api_get("/x/relation/tags")
    return text_result(json.dumps(tags, ensure_ascii=False))


def tool_create_group(args):
    raw_name = args.get("name")
    if raw_name is None:
        return text_result("name 不能为空", True)
    if not isinstance(raw_name, str):
        return text_result("name 必须是字符串", True)
    name = raw_name.strip()
    if not name:
        return text_result("name 不能为空", True)
    d = bili.api_post("/x/relation/tag/create", {"tag": name})
    return text_result(
        json.dumps({"ok": True, "name": name, "data": d}, ensure_ascii=False)
    )


def tool_assign_group(args):
    try:
        fids = bili.parse_fids(args.get("fids"))
    except (TypeError, ValueError) as e:
        return text_result(str(e), True)
    if not fids:
        return text_result("fids 不能为空", True)

    try:
        tagids, resolved_names = bili.resolve_tagids(
            tagid=args.get("tagid"),
            tagids=args.get("tagids"),
            group=args.get("group"),
            groups=args.get("groups"),
        )
    except (TypeError, ValueError) as e:
        return text_result(str(e), True)

    dry_run = args.get("dry_run", False)
    if not isinstance(dry_run, bool):
        return text_result("dry_run 必须是布尔值", True)
    if dry_run:
        preview = {
            "ok": True,
            "dry_run": True,
            "count": len(fids),
            "fids": fids,
            "tagids": tagids,
            "tagid": int(tagids[0]) if len(tagids) == 1 else ",".join(tagids),
        }
        if resolved_names:
            preview["groups"] = resolved_names
        return text_result(json.dumps(preview, ensure_ascii=False))

    def _on_retry(attempt, offset, err, wait):
        log(f"assign retry {attempt} @{offset}: {err} (wait {wait}s)")

    def _on_progress(moved, total, chunk, err):
        if err is not None:
            log(f"assign failed chunk ({len(chunk)} users): {err}")

    res = bili.assign_users(
        fids,
        tagids,
        chunk_size=30,
        sleep=0.8,
        retries=2,
        progress_cb=_on_progress,
        retry_cb=_on_retry,
    )
    if resolved_names:
        res["groups"] = resolved_names
    return text_result(
        json.dumps(res, ensure_ascii=False),
        is_error=not res["ok"],
    )


def tool_dump_followings(args):
    res = bili.dump_followings(_data_dir())
    return text_result(
        json.dumps(
            {
                "count": res["count"],
                "json": res["json"],
                "tsv": res["tsv"],
            },
            ensure_ascii=False,
        )
    )


def _match_tagid(raw_tags, target_tagid):
    tag_list = []
    if isinstance(raw_tags, list):
        for t in raw_tags:
            if isinstance(t, int) and not isinstance(t, bool):
                tag_list.append(t)
            elif isinstance(t, str):
                s = t.strip()
                if bili._INT_RE.match(s):
                    tag_list.append(int(s))
    if target_tagid == 0:
        return not tag_list or 0 in tag_list
    return target_tagid in tag_list


def tool_find_following(args):
    raw_query = args.get("query")
    if raw_query is not None and not isinstance(raw_query, str):
        return text_result("query 必须是字符串", True)
    q = (raw_query or "").strip().lower()

    raw_tagid = args.get("tagid")
    filter_tagid = None
    if raw_tagid is not None:
        if isinstance(raw_tagid, bool) or not isinstance(raw_tagid, int):
            return text_result("tagid 必须是整数", True)
        filter_tagid = raw_tagid

    raw_limit = args.get("limit")
    if raw_limit is None:
        limit = 20
    elif isinstance(raw_limit, bool) or not isinstance(raw_limit, int):
        return text_result("limit 必须是正整数", True)
    elif raw_limit <= 0 or raw_limit > 500:
        return text_result("limit 必须在 1 到 500 之间", True)
    else:
        limit = raw_limit

    jp = os.path.join(_data_dir(), "followings.json")
    if not os.path.exists(jp):
        return text_result(
            "还没有关注列表缓存，先调用 bili_dump_followings",
            True,
        )
    try:
        with open(jp, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        return text_result(f"无法读取关注列表缓存（{jp}）: {e}", True)
    if not isinstance(data, dict):
        return text_result(
            "关注列表缓存格式无效，请重新调用 bili_dump_followings", True
        )

    raw_list = data.get("list")
    if raw_list is None:
        raw_list = []
    elif not isinstance(raw_list, list):
        return text_result(
            "关注列表缓存格式无效，请重新调用 bili_dump_followings", True
        )

    hits = []
    total_matches = 0
    for it in raw_list:
        if not isinstance(it, dict):
            continue
        raw_tags = it.get("tag")
        tags = raw_tags if isinstance(raw_tags, list) else []
        if filter_tagid is not None and not _match_tagid(tags, filter_tagid):
            continue
        raw_mid = it.get("mid")
        mid_str = "" if raw_mid is None else str(raw_mid)
        uname_str = "" if it.get("uname") is None else str(it.get("uname"))
        sign_str = "" if it.get("sign") is None else str(it.get("sign"))
        blob = (mid_str + " " + uname_str + " " + sign_str).lower()
        if q in blob:
            total_matches += 1
            if len(hits) < limit:
                hits.append(
                    {
                        "mid": mid_str,
                        "uname": it.get("uname"),
                        "sign": it.get("sign"),
                        "tag": tags,
                    }
                )
    out = {
        "query": q,
        "total_matches": total_matches,
        "truncated": total_matches > len(hits),
        "hits": hits,
    }
    if filter_tagid is not None:
        out["tagid"] = filter_tagid
    return text_result(json.dumps(out, ensure_ascii=False))


def tool_user_tags(args):
    raw_fid = args.get("fid")
    if isinstance(raw_fid, bool) or not isinstance(raw_fid, (int, str)):
        return text_result("fid 必须是单个正整数用户 mid", True)
    try:
        fids = bili.parse_fids([raw_fid])
    except (TypeError, ValueError) as e:
        return text_result(str(e), True)
    if len(fids) != 1:
        return text_result("fid 必须是单个正整数用户 mid", True)
    fid = fids[0]
    raw_d = bili.api_get("/x/relation", {"fid": fid})
    d = raw_d if isinstance(raw_d, dict) else {}
    return text_result(
        json.dumps(
            {
                "fid": fid,
                "tag": d.get("tag"),
                "special": d.get("special"),
                "attribute": d.get("attribute"),
            },
            ensure_ascii=False,
        )
    )


TOOLS = [
    {
        "name": "bili_status",
        "description": "检查 B 站登录态，返回当前账号 mid、昵称与 isLogin。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "bili_list_groups",
        "description": "列出当前账号的全部关注分组（tagid、名称、人数）。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "bili_create_group",
        "description": "新建一个关注分组。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "分组名称"},
            },
            "required": ["name"],
        },
    },
    {
        "name": "bili_assign_group",
        "description": (
            "把一批关注用户设置到指定分组（替换语义，会整体覆盖原分组；"
            "支持按 group/groups 或 tagid/tagids 指定一个或多个分组，支持 dry_run 预览）。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "fids": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "用户 mid 列表（也兼容逗号分隔字符串）",
                },
                "group": {"type": "string", "description": "单个分组名称，如 电工电气"},
                "groups": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "多个分组名称列表（让用户同时属于多个分组）",
                },
                "tagid": {"type": "integer", "description": "单个分组 id"},
                "tagids": {
                    "type": "array",
                    "items": {"type": "integer"},
                    "description": "多个分组 id 列表（0 表示默认分组）",
                },
                "dry_run": {
                    "type": "boolean",
                    "description": "设为 true 时仅校验并预览，不修改账号",
                },
            },
            "required": ["fids"],
        },
    },
    {
        "name": "bili_dump_followings",
        "description": "拉取全部关注列表，落盘 followings.json / followings.tsv。",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "bili_find_following",
        "description": "在本地关注列表缓存里按 mid、昵称或简介搜索，支持按 tagid 过滤分组（0=默认分组）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "关键词（可为空字符串以列出分组内成员）",
                },
                "tagid": {
                    "type": "integer",
                    "description": "可选：按分组 tagid 过滤（0 表示默认分组）",
                },
                "limit": {
                    "type": "integer",
                    "description": "最多返回条数（1-500，默认 20）",
                },
            },
            "required": [],
        },
    },
    {
        "name": "bili_user_tags",
        "description": "查询某个用户当前所在的分组（tag 数组）。",
        "inputSchema": {
            "type": "object",
            "properties": {
                "fid": {"type": "string", "description": "用户 mid"},
            },
            "required": ["fid"],
        },
    },
]

HANDLERS = {
    "bili_status": tool_status,
    "bili_list_groups": tool_list_groups,
    "bili_create_group": tool_create_group,
    "bili_assign_group": tool_assign_group,
    "bili_dump_followings": tool_dump_followings,
    "bili_find_following": tool_find_following,
    "bili_user_tags": tool_user_tags,
}

_NOTIFICATION_METHODS = frozenset(
    (
        "notifications/initialized",
        "initialized",
        "notifications/cancelled",
        "notifications/progress",
        "notifications/roots/list_changed",
    )
)


def handle_message(msg):
    """Process one parsed JSON-RPC object. Returns response dict or None."""
    if not isinstance(msg, dict):
        return {
            "jsonrpc": "2.0",
            "id": None,
            "error": {"code": -32600, "message": "invalid request"},
        }
    has_id = "id" in msg and msg["id"] is not None
    mid = msg.get("id")
    method = msg.get("method")
    if not isinstance(method, str) or not method:
        if not has_id:
            return None
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "error": {"code": -32600, "message": "invalid request: missing method"},
        }

    raw_params = msg.get("params")
    if raw_params is None:
        params = {}
    elif isinstance(raw_params, dict):
        params = raw_params
    else:
        if not has_id:
            return None
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "error": {"code": -32602, "message": "invalid params: expected object"},
        }

    if method in _NOTIFICATION_METHODS or (
        method.startswith("notifications/") and not has_id
    ):
        return None
    if not has_id:
        # JSON-RPC 2.0: notifications without id must not receive a response
        return None

    if method == "initialize":
        ver = params.get("protocolVersion")
        if not isinstance(ver, str) or not ver.strip():
            ver = "2024-11-05"
        return {
            "jsonrpc": "2.0",
            "id": mid,
            "result": {
                "protocolVersion": ver,
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "bili-groups", "version": bili.VERSION},
            },
        }
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        name = params.get("name")
        if not isinstance(name, str) or not name:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {
                    "code": -32602,
                    "message": "invalid params: name must be a non-empty string",
                },
            }
        raw_args = params.get("arguments")
        if raw_args is None:
            tool_args = {}
        elif isinstance(raw_args, dict):
            tool_args = raw_args
        else:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {
                    "code": -32602,
                    "message": "invalid params: arguments must be an object",
                },
            }
        fn = HANDLERS.get(name)
        if not fn:
            return {
                "jsonrpc": "2.0",
                "id": mid,
                "error": {"code": -32602, "message": f"unknown tool: {name}"},
            }
        try:
            result = fn(tool_args)
        except Exception as e:
            result = text_result(f"ERROR: {e}", True)
        return {"jsonrpc": "2.0", "id": mid, "result": result}

    return {
        "jsonrpc": "2.0",
        "id": mid,
        "error": {"code": -32601, "message": f"method not found: {method}"},
    }


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except json.JSONDecodeError:
            send(
                {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": "parse error"},
                }
            )
            continue
        try:
            resp = handle_message(msg)
        except Exception as e:
            log(f"internal error: {e}")
            req_id = msg.get("id") if isinstance(msg, dict) else None
            if req_id is not None:
                resp = {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "error": {"code": -32603, "message": f"internal error: {e}"},
                }
            else:
                resp = None
        if resp is not None:
            send(resp)


if __name__ == "__main__":
    main()
