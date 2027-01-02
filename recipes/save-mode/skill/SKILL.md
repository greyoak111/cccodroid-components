---
name: save-mode
description: 存档模式（Save Mode）——让会话之间不丢状态的文件化工作区：交接条 HANDOFF.md、项目记忆索引、会话尾部预览。用于用户说「继续上次任务」「读档」「写交接条」「存档」「跨会话保持上下文」时，或需要在会话开始时恢复先前的工作状态时。
---

# 存档模式（Save Mode）

一套文件化的会话接续办法：所有状态都存在工作区的普通文件里，钩子只负责在正确的时机提示 Claude 去读或去写，不注入正文、不替用户选项目。

## 运行链路

调用一层层走下来是这样的：

1. **`save-mode` 命令** → `$PREFIX/bin/save-mode`。这是组件写进去的 shell 包装，只负责找到组件自己的目录、确认 `python3` 在不在，然后把参数转给下一层。缺了它说明组件没装好，跑 `ls $PREFIX/bin/save-mode` 确认。
2. **`python3`** → 由 Termux 包 `python` 提供（本配方的 `roots` 就是它）。没有 Python 时包装脚本会直接报「没找到 python3」并退出，不留下半套配置。
3. **`lib/setup.py`** → 真正读写设置文件的逻辑：读现有 JSON、只替换自己那几条钩子、先备份再原子写入。它失败时会明确说是文件不是合法 JSON 还是路径不对，不会静默跳过。
4. **`scripts/*.py`** → 上游 AOKAOKA/save-mode 的钩子本体，由 Claude Code 在对应事件触发时执行。**钩子不是常驻服务**，只有事件发生才跑一次。

确认走的是哪条路：

```sh
command -v save-mode          # 应该有输出，指向 $PREFIX/bin/save-mode
save-mode status              # 看当前项目挂了哪几条钩子
```

`status` 里列出的每条命令的路径，就是 Claude Code 将来实际执行的那条——路径对不上就是装错了项目或脚本被挪过。

## 装好之后先做什么

在你要启用的工作区里挂钩子：

```sh
cd /path/to/workspace
save-mode install            # 写到 ./.claude/settings.local.json
save-mode status             # 看挂上了没
save-mode remove             # 随时撤掉
```

想全局生效才用 `save-mode install --scope user`。默认只改当前项目，避免影响别的项目。

装完要开一个新会话才生效；当前会话不会因为改了设置就重新加载钩子。

## 钩子在做什么

| 事件 | 脚本 | 作用 |
|---|---|---|
| SessionStart | `session-start-pointer.py` | 只打印一行交接条路径，不注入正文；已提示过的会话恢复时不重复，压缩后重新提示 |
| Stop | `protocol-check.py` | 用户明确说「继续」但还没确认读过交接条时，提醒一次，不拦回复 |
| PreToolUse | `handoff-store.py guard` | 拒绝用编辑工具直接写 `HANDOFF.md`，必须走带版本校验的保存 |
| SessionEnd | `session-end-capture.py` | 可选：留一段会话尾部预览，带条数与保留期 |

## 交接条怎么读写

永远不要用 Write / Edit 直接改 `HANDOFF.md`，用命令：

```sh
python3 -I <组件目录>/scripts/handoff-store.py read
# 在独立草稿里改，再：
python3 -I <组件目录>/scripts/handoff-store.py save --expect <revision> --from <草稿的绝对路径>
```

`read` 会同时给出正文和 `revision`；`save` 带 `--expect` 做乐观并发校验，退出码 3 表示版本已变——这时保留草稿、重新读、合并后重试，不要拿新版本号盲覆盖。

交接条上限 120 行 / 12,000 字节，超了就往 `HANDOFF-archive.md` 归拢。不写密钥，不贴对话原文。

## 记忆索引

```sh
python3 -I <组件目录>/scripts/memory-find.py --project <代号> <关键词>   # 只返回命中条目路径
python3 -I <组件目录>/scripts/memory-index-sync.py --dry-run            # 预览要补的索引行
```

`memory-index-sync.py` 只增不删不重排，文件名已在 `MEMORY.md` 里链接过就跳过。

## 会话尾部预览

`session-end-capture.py` 默认关闭。要开就把它挂到 SessionEnd，参数 `--retention-days N --max-records N --preview-chars N` 控制保留量。它保存的是脱敏后的短预览，不是完整对话。

## 注意

- 钩子只提示、不代劳：看到指针不等于已经读过档案，要继续工作前先 `handoff-store.py read`。
- 换项目时用 `--project` 指到对应工作区，不要默认用当前目录就以为挂对了。
- 组件安装不会自动改你的设置；钩子没挂上时表现为「会话开始没有那行指针」，先跑 `save-mode status` 确认。
