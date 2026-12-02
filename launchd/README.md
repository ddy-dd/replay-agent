# 定时任务（launchd）

这里放着两张**「纸条」的原件** —— 告诉 macOS 什么时候跑哪条命令。系统里跑的那两份是
从这儿复制过去的，不是同一份文件。纸条的正式名字叫 plist。

| 原件 | 什么时候 | 跑什么 | 花不花钱 |
| --- | --- | --- | --- |
| `local.reply-agent.daily.plist` | 每天 05:00 | `python -m src.main` | **花**（每天抽事实 + 灌记忆索引；两张卡都不写） |
| `local.reply-agent.weekly.plist` | 周一 04:00 | `rag_cli weekly --apply` | **花**（同步 + 算热度 + 渲这一周的关系卡和我的画像） |

两条都跑完就退出，不在进程里守夜：怎么跑一次、退出码什么意思，全在 `stacks/daily.py` /
`stacks/rag.py` 那边，这里只负责"什么时候叫它"。

> 另外，**微信直连**那条（OpenClaw gateway）是它自己装的 LaunchAgent
> `ai.openclaw.gateway`，不在上面这张表里，也不归这里管；见
> `integrations/openclaw-wechat/README.md`。

## 装

**launchd 只读 `~/Library/LaunchAgents/`，plist 放别处它不认** —— 所以复制这一步不能省：

```bash
mkdir -p data/logs                        # plist 里的日志落点，得先有
cp launchd/*.plist ~/Library/LaunchAgents/
launchctl load -w ~/Library/LaunchAgents/local.reply-agent.daily.plist
launchctl load -w ~/Library/LaunchAgents/local.reply-agent.weekly.plist
launchctl list | grep reply-agent        # 两条都在就对了
```

`launchctl list` 里第二列是**上次的退出码**：`0` 正常，`1` 是**没接住的异常**
（Python traceback —— 代码/环境问题，去看日志），`2` 没配模型 key，`3` 有 key
但一个片段都没跑成（key 失效 / 额度用尽 / 模型名写错），或者消息一条都没拉到
（wechat-cli 没登录 / 一直超时）。`1` 跟 `2`、`3` 都不是一回事：它不是"哪一步没成"，
是那一轮直接崩了，所以三个分开看。

weekly 那条只有 `0` / `3`：`0` 包括"这周没人说话"（拉成功了、只是没有新消息），
`3` 才是同步整段没跑成、或一个人都没算成。

## 5:00 那轮弹「访问其他 App 的数据」

`wechat-cli` 读的是 `~/Library/Containers/com.tencent.xinWeChat/...`，这个目录受 macOS
的 TCC 保护。**在终端里手动跑不弹，是因为终端 App 有「完全磁盘访问」**；launchd 跑的时候
父进程是 `caffeinate` / `.venv/bin/python`，没有这个权限，于是每天早上 5:00 弹一次
「“python3.14”想要访问其他 App 的数据」，没人点就一直卡着，`wechat-cli` 在 120 秒后
超时 —— 日志里表现为"这一轮 14 个人一条消息都没拉到"。

**这道授权只能手动点一次，脚本写不进去**：TCC 数据库受 SIP 保护（`csrutil status`
是 enabled），`tccutil` 也只能重置、不能授权。

系统设置 → 隐私与安全性 → 完全磁盘访问，把这两个加进去（⌘⇧G 贴路径）：

```
/Users/you/.local/share/uv/python/cpython-3.14.4-macos-aarch64-none/bin/python3.14
/Users/you/.nvm/versions/node/v24.16.0/bin/node
```

- 第一个是 `.venv/bin/python` 的真实路径（`readlink` 一下就知道），daily / weekly 两条都靠它；
- 第二个是 OpenClaw gateway 的 Node，微信直连那条读同一个目录。

**加真实的解释器路径，不要加 `.venv/bin/python` 软链**：TCC 记的是真实二进制。
这个授权是系统级的，重启不丢；但 **uv 升级 Python、或 nvm 换 Node 版本后路径会变，
要重新加一次**。查有没有生效：

```bash
sqlite3 "/Library/Application Support/com.apple.TCC/TCC.db" \
  "select client from access where service='kTCCServiceSystemPolicyAllFiles';"
```

加完可以立刻验一次（不花钱）：

```bash
launchctl kickstart -p gui/$UID/local.reply-agent.weekly
tail -f data/logs/weekly.log
```

## 改

改了这里的模板，**复制那一步要重来一遍**，而且得先卸掉旧的：

```bash
launchctl bootout gui/$UID/local.reply-agent.daily     # 先卸
cp launchd/*.plist ~/Library/LaunchAgents/             # 再复制
launchctl load -w ~/Library/LaunchAgents/local.reply-agent.daily.plist
```

不卸的话，系统里跑的还是旧那份，你改的没生效 —— 而且**不报错**。

## 看 / 停 / 现在就跑一次

```bash
tail -f data/logs/daily.log                # 它打印了什么（launchd 那边没人翻，所以落文件）
tail -f data/logs/weekly.log
launchctl kickstart -p gui/$UID/local.reply-agent.weekly    # 别等周一，现在就跑一次
launchctl bootout gui/$UID/local.reply-agent.daily          # 停（下次开机也不会自己回来）
```

`kickstart` **daily 那条会真花钱**（一轮真调模型），别随手试；weekly 不花钱，随便跑。
日志落在项目的 `data/logs/`（`data/` 不进版本库），不是 `~/Library/LaunchAgents/`，
也不是系统的 `/Library/Logs`。

## 两处踩过才知道的

- **`WorkingDirectory` + `PYTHONPATH=.` 不写**，`python -m src.xxx` 会
  `ModuleNotFoundError` —— 闹钟不会替你 `cd`，你手动敲命令时是 shell 帮你站对了目录。
- **`PATH` 不写**，launchd 给的只有 `/usr/bin:/bin`，找不到 `/opt/homebrew/bin/wechat-cli`
  （它其实是个软链，指向 `/Users/you/project/wechat-cli/venv/bin/wechat-cli`）。
  第一次 kickstart 就是这么炸的，日志里躺着一整段 traceback。
- **机器睡着时，launchd 只在 maintenance dark wake 里叫它跑 45 秒左右**，然后系统
  又睡回去，`wechat-cli` 子进程跟着被挂起 —— 2026-10-19 05:00 和 04:00 两轮都是这么
  攒满 120 秒超时的。所以两条的 `ProgramArguments` 外面都套了
  `/usr/bin/caffeinate -i -s`：这一轮跑完之前不许睡。别删。

## 换机器要改什么

两张纸条里的路径都是**写死的绝对路径**（`/Users/you/project/reply-agent/...`）：
解释器、工作目录、日志落点。换机器 / 换目录的话，照着改这四类值：

1. `ProgramArguments` 里那个 python
2. `WorkingDirectory`
3. `StandardOutPath` / `StandardErrorPath`
4. `PATH`（如果 `wechat-cli` 不在 `/opt/homebrew/bin`）

`Label` 里的 `local.` 前缀是给"这台机器自己的"服务用的，跟别人的服务区分开。
