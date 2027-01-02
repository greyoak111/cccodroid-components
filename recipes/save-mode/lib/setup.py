#!/usr/bin/env python3
"""Install or remove the save-mode hooks in Claude Code settings.

The hooks can be installed at two scopes:

  user  (~/.claude/settings.json)
  local (<project>/.claude/settings.local.json)

Hook groups this tool writes are recognised by the script path in their command,
so repeated runs replace only our own entries and never duplicate or disturb
hooks you added yourself.  Removal only touches those groups.  No extra fields
are written into the settings file, keeping it valid for Claude Code's schema.

Usage:
  setup.py install --scope local --project /path/to/workspace [--scripts DIR]
  setup.py remove  --scope local --project /path/to/workspace
  setup.py status  --scope local --project /path/to/workspace
"""

import argparse
import json
import os
import shutil
import sys
from datetime import datetime
from pathlib import Path

SAVE_MODE_TAG = "save-mode"

SCRIPTS_MARKER = "save-mode"

# 只认这几个脚本名，避免把别处同名或含 "save-mode" 字样的钩子误判成自己的
OUR_SCRIPTS = {
    "session-start-pointer.py",
    "session-end-capture.py",
    "protocol-check.py",
    "handoff-store.py",
}

# event -> (matcher or None, script, extra args, timeout)
HOOKS = [
    ("SessionStart", "startup|resume|clear|compact", "session-start-pointer.py", [], 5),
    ("SessionEnd", None, "session-end-capture.py",
     ["--retention-days", "7", "--max-records", "100", "--preview-chars", "600"], 15),
    ("Stop", None, "protocol-check.py", [], 10),
    ("PreToolUse", "Write|Edit|MultiEdit", "handoff-store.py", ["guard"], 5),
]


def settings_path(scope, project):
    if scope == "user":
        return Path(os.path.expanduser("~/.claude/settings.json"))
    base = Path(project or os.getcwd()).resolve()
    if not base.is_dir():
        raise SystemExit(f"project directory does not exist: {base}")
    name = "settings.local.json" if scope == "local" else "settings.json"
    return base / ".claude" / name


def read_settings(path):
    if not path.exists():
        return {}
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise SystemExit(f"cannot read {path}: {exc}")
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise SystemExit(f"{path} is not valid JSON ({exc}); fix it before installing")
    if not isinstance(data, dict):
        raise SystemExit(f"{path} does not contain a JSON object")
    return data


def backup(path):
    if not path.exists():
        return None
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    dest = path.with_name(f"{path.name}.before-save-mode-{stamp}")
    shutil.copy2(path, dest)
    return dest


def write_settings(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def is_ours(group):
    """True when every command in the group runs one of our hook scripts."""
    if not isinstance(group, dict):
        return False
    commands = [h.get("command", "") for h in (group.get("hooks") or []) if isinstance(h, dict)]
    if not commands:
        return False
    return all(any(name in c for name in OUR_SCRIPTS) for c in commands)


def build_group(matcher, command, timeout):
    group = {"hooks": [{"type": "command", "command": command, "timeout": timeout}]}
    if matcher:
        group["matcher"] = matcher
    return group


def command_for(scripts, script, extra, workspace):
    parts = ["python3", "-I", str(Path(scripts).resolve() / script)]
    # 显式带 --workspace：钩子脚本默认用 CLAUDE_PROJECT_DIR，缺了它会退到
    # “脚本所在目录的上两级”，而组件装在 libexec/devkit/components/ 下会指错。
    parts += ["--workspace", str(workspace)]
    return " ".join(parts + list(extra))


def install(args):
    path = settings_path(args.scope, args.project)
    scripts = Path(args.scripts).resolve()
    if not (scripts / "session-start-pointer.py").is_file():
        raise SystemExit(f"scripts directory looks wrong: {scripts}")

    data = read_settings(path)
    hooks = data.setdefault("hooks", {})
    if not isinstance(hooks, dict):
        raise SystemExit('"hooks" in the settings file is not an object')

    # 同一份设置文件里的钩子命令都指向同一个工作区；
    # user 作用域没有隐含项目，必须显式给 --project
    if args.scope == "user":
        if not args.project:
            raise SystemExit("--project is required for --scope user "
                             "(the hooks need to know which workspace they belong to)")
        workspace = Path(args.project).resolve()
        if not workspace.is_dir():
            raise SystemExit(f"project directory does not exist: {workspace}")
    else:
        workspace = path.parent.parent
    added = []
    for event, matcher, script, extra, timeout in HOOKS:
        groups = hooks.setdefault(event, [])
        if not isinstance(groups, list):
            raise SystemExit(f'"hooks.{event}" is not a list')
        groups[:] = [g for g in groups if not is_ours(g)]
        groups.append(build_group(matcher, command_for(scripts, script, extra, workspace), timeout))
        added.append(event)

    saved = backup(path)
    write_settings(path, data)
    print(f"installed {len(added)} hook(s) into {path}")
    for event in added:
        print(f"  {event}")
    if saved:
        print(f"backup: {saved}")
    return 0


def remove(args):
    path = settings_path(args.scope, args.project)
    if not path.exists():
        print(f"nothing to do: {path} does not exist")
        return 0
    data = read_settings(path)
    hooks = data.get("hooks")
    if not isinstance(hooks, dict):
        print(f"nothing to do: no hooks in {path}")
        return 0

    removed = []
    for event in list(hooks):
        groups = hooks.get(event)
        if not isinstance(groups, list):
            continue
        kept = [g for g in groups if not is_ours(g)]
        if len(kept) != len(groups):
            removed.append(event)
        if kept:
            hooks[event] = kept
        else:
            del hooks[event]

    if not removed:
        print(f"nothing to do: no save-mode hooks in {path}")
        return 0

    saved = backup(path)
    write_settings(path, data)
    print(f"removed save-mode hooks from {path}")
    for event in removed:
        print(f"  {event}")
    if saved:
        print(f"backup: {saved}")
    return 0


def status(args):
    path = settings_path(args.scope, args.project)
    data = read_settings(path)
    hooks = data.get("hooks") if isinstance(data.get("hooks"), dict) else {}
    print(f"file: {path}")
    if not path.exists():
        print("state: missing")
        return 0
    found = False
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            continue
        mine = [g for g in groups if is_ours(g)]
        if not mine:
            continue
        found = True
        for g in mine:
            for h in g.get("hooks") or []:
                print(f"  {event}: {h.get('command', '')}")
    print("state: installed" if found else "state: not installed")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="Install save-mode hooks into Claude Code settings")
    sub = parser.add_subparsers(dest="cmd", required=True)

    for name, fn in (("install", install), ("remove", remove), ("status", status)):
        p = sub.add_parser(name)
        p.add_argument("--scope", choices=("user", "local", "project"), default="local")
        p.add_argument("--project", default=None, help="project directory for local/project scope")
        if name == "install":
            p.add_argument("--scripts", default=str(Path(__file__).resolve().parent),
                           help="directory holding the hook scripts")
        p.set_defaults(func=fn)

    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
