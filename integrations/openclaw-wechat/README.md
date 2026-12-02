# OpenClaw 微信直连入口

把 OpenClaw 的微信单聊转给本仓库的回复链：用户在微信里发「帮我回复 …」，
`reply_dispatch` 钩子接管这一轮，跑 `src/interfaces/cli/wechat_bridge.py`，把
`[进度] …` 补发成聊天里的短句，最后把 stdout 的答案作为最终回复发出去。

**不经过 OpenClaw 自己的模型** —— 钩子 return `handled` 之后，它就不再调自己的
agent。这样只花回复链本来就要花的那一次钱，也不会把「认了谁、备了什么料」这些
内部细节当聊天发出去。

进来先过同一张路由表：回复 / 旅游 / 查记录 / 闲聊各走各的链；装了主 Agent 时，
"要干活"的那几类交给它调度（连调几个子 Agent 也行）。路由自己不会调模型。

**等待期间先说几句**：桥把每一步的短句写成 `[进度] …`（stderr）；插件按行读，
用宿主的 `ctx.dispatcher.sendBlockReply()` 发进同一个会话（「这是回复请求，正在找
最近的话」「看懂了，问的是「小红」」「查了一下记录，找到 2 条」），让用户知道没卡住。
其余 stderr（告警、traceback）只进 `console.error` / 宿主日志。最终答案走
`sendFinalReply()`，一定发；进度受 `ProgressReporter` 的 1.5 秒间隔限制，挤在一起
的几条会只发前一条，后台仍一条不少。

企业微信那条（`src/interfaces/cli/wecom_cli.py`）跟这条并行，两边共用
`Dispatcher`（里面是 `handle_text`），改回复逻辑只改一处。**两个入口都长期保留**，
不是谁替代谁。

插件把这一轮的 `chat_id` / `sender_id` / `message_id` 一起递进来（JSON 走 stdin），
桥再原样放进 `InboundMessage`；`channel` 固定成 `openclaw`。这几个 id 会写进
`job_run` 的详情，后台能看出这一轮走了哪一端，以后幂等和旅游会话也挂它们。

## 依赖

- Node **24.16.0**（`openclaw@2026.10.5` 的 engines 要求；nvm 默认不是 24.16 时要显式切过去）
- 仓库自己的 `.venv`（插件用 `.venv/bin/python`，不碰系统 Python）
- `openclaw-weixin` 通道已经扫码登录
- gateway 配了 token（`gateway.auth.mode = "token"`），否则通道起不来
  （报 `gateway channels.start requires credentials before opening a websocket`）

## 装

```bash
cd /Users/you/project/reply-agent
source ~/.nvm/nvm.sh && nvm use 24.16.0

# 1. 插件——用软链指回本仓库，改 index.js 不用重装
openclaw plugins install --link "$PWD/integrations/openclaw-wechat" \
  --force --accept-capabilities
openclaw plugins enable reply-agent-wechat-bridge

# 2. 把仓库根目录显式告诉插件（不能靠 import.meta.url 反推，见下）
openclaw config set plugins.entries.reply-agent-wechat-bridge.config.repoRoot "$PWD"

# 3. gateway 做成开机自启，并钉死 Node 24.16 的绝对路径
#    （nvm 的默认版本仍是 24.15，这里不让它跟着默认版本漂）
openclaw gateway install --force --allow-unconfigured \
  --runtime-path "$(nvm which 24.16.0)"
```

**改完 `index.js` 要重启 gateway**（`openclaw gateway restart`）：软链只保证下次
加载读的是新文件，正在跑的进程里还是旧代码。

`repoRoot` 不能省：OpenClaw 运行时会把本地插件**拷进**
`~/.openclaw/tmp/plugin-captures/...`，插件里的 `import.meta.url` 指向那份拷贝，
从拷贝往上两级找 `.venv` 会找不到（微信里会收到 `spawn ... ENOENT`）。所以仓库根
必须走配置，不猜。

`gateway install` 会写一张 `~/Library/LaunchAgents/` 里的 plist 并立刻启动；
它跟 `launchd/` 下那两张每日/每周任务是**两回事**，互不影响。

## 看

```bash
openclaw gateway status
openclaw channels status
openclaw plugins inspect reply-agent-wechat-bridge --runtime --json
openclaw config get plugins.entries.reply-agent-wechat-bridge.config.repoRoot
```

`channels status` 里 `openclaw-weixin ...: enabled, configured, running` 就对了；
`plugins inspect --runtime` 里 `hookCount: 1`、`typedHooks` 含
`reply_dispatch` 才算钩子挂上。`--runtime` 不能省：不加它只读静态元数据，
`hookCount` 会显示 0。gateway 日志里应该有一行
`[reply-agent] repo root: /Users/.../reply-agent`。

日志（服务自己的 stdout/stderr，和 OpenClaw 主日志）：

```bash
openclaw logs --follow
tail -f ~/Library/Logs/openclaw/gateway.log
tail -f "/tmp/openclaw/openclaw-$(date +%F).log"
```

插件每轮会打两行：`[reply-agent] inbound N chars from ... (message ...)` /
`outbound N chars`；出错时打 `[reply-agent] bridge failed: ...`，并且只把
stderr 最后三行发回微信。

`gateway status` 可能提示 service PATH 里带了 nvm —— 安装时是在 nvm 环境里跑的，
服务本身用的是绝对路径的 Node 24.16，不影响运行。

## 排错

- 微信里收到 `[!] 回复助手出错：spawn ... ENOENT`：多半是 `repoRoot` 没配或配错。
  用上面的 `openclaw config get ...` 看一眼，值应该是仓库根目录（含 `.venv/` 和
  `src/`）。
- `plugins inspect --runtime` 里 `hookCount: 0`：插件没加载，先看
  `openclaw plugins doctor` 和 gateway 日志。

## 手动试桥

```bash
cd /Users/you/project/reply-agent
.venv/bin/python -m src.interfaces.cli.wechat_bridge "今天天气不错"

# 跟插件一样走 stdin JSON，顺便看元数据有没有带进去
echo '{"chat_id":"chat-1","sender_id":"user-1","message_id":"msg-1","text":"今天天气不错"}' \
  | .venv/bin/python -m src.interfaces.cli.wechat_bridge
```

「今天天气不错」不是回复句式，会直接回使用说明 —— **不碰模型、不花钱**。
真要试「帮我回复 …」才会调用回复链。

## 停 / 卸

```bash
openclaw gateway stop                 # 停服务（下次开机也不回来）
openclaw gateway start                # 再开
openclaw plugins disable reply-agent-wechat-bridge
openclaw plugins uninstall reply-agent-wechat-bridge
```

停掉 gateway 只影响微信这条；企业微信那条是独立的 Python 进程，不受影响。
