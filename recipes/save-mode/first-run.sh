#!/system/bin/sh
# save-mode 组件安装后执行：把存档模式钩子挂进项目的 .claude/settings.local.json。
#
# 这里只在“当前工作区”这一层挂 local 作用域，不改用户级设置：
#   用户级 ~/.claude/settings.json 归用户和 cccodroid 自己管，
#   组件擅自往里写钩子会和应用“用户配置校验”打架，也可能覆盖用户已有的钩子。
#
# 想挂到用户级（全局生效）时手动执行：
#   python3 -I "$SM_HOME/lib/setup.py" install --scope user

set -u

SM_HOME="${SM_HOME:-$(cd "$(dirname "$0")" && pwd)}"
PY="$(command -v python3 || true)"

if [ -z "$PY" ]; then
  echo "save-mode: 没找到 python3，跳过钩子安装（脚本已就位，装好 Python 后再跑一次本脚本）" >&2
  exit 0
fi

PROJECT="${SM_PROJECT:-${CLAUDE_PROJECT_DIR:-$(pwd)}}"

if [ ! -d "$PROJECT" ]; then
  echo "save-mode: 工作区 $PROJECT 不存在，跳过钩子安装" >&2
  exit 0
fi

"$PY" -I "$SM_HOME/lib/setup.py" install \
  --scope local \
  --project "$PROJECT" \
  --scripts "$SM_HOME/scripts"

echo "save-mode: 钩子脚本在 $SM_HOME/scripts，卸载用 lib/setup.py remove"
exit 0
