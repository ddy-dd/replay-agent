# 回复助手（reply-agent）

一个**只在这台机器上跑**的微信回复助手：读本机的聊天记录（通过 `wechat-cli`），
给每个联系人建画像和细节记忆，回答"这条消息我该怎么回"，也能替某个人排旅行行程。
企业微信那边可以接成机器人，微信那边可以接 OpenClaw。

数据全部留在本地：聊天记录、画像、调用流水都在一个 SQLite 里（`data/reply_agent.db`），
出网的只有模型/嵌入/地图/企业微信这几类调用。**任何写入微信的动作都不做** ——
它是参谋，不替你按发送。

---

## 能做什么

| 能力 | 一句话 | 入口 |
| --- | --- | --- |
| **回复建议** | 对方在等你回什么，给 3 条候选 + 依据 | `reply_cli` / 企微机器人 |
| **联系人画像** | 从聊天片段抽事实，渲染成一张卡（底子、场景、态度） | `profile_cli` / 后台 |
| **细节记忆（RAG）** | 事实进向量库，回答时按这句话检索旧事 | 每天自动维护 |
| **我的画像** | 汇总"我是什么样的人"：风格基线 + 对不同关系的口径 | 每周自动 |
| **旅行行程** | 读对方偏好 → 带地图排行程 → 确定性校验 → 最多改一版 | `travel_cli` / 机器人 |
| **主 Agent** | 一句话里同时要"查人 + 排行程"时，自己挑子 Agent 连调 | `[agent] enabled = true` |
| **后台** | 每次调用的 token/耗时/成功失败、每条链的流水、画像版本 | `dashboard_cli` |

三条链各自一份 prompt、各自一套 DTO，**不互相兜底**（回复链失败不会掉进旅游链）。

---

## 前提

| 要什么 | 说明 |
| --- | --- |
| **macOS** | `wechat-cli` 读的是 Mac 微信的本地库；定时任务用的是 launchd |
| **Python ≥ 3.14** | `pyproject.toml` 里写死的（当前开发环境 3.14.4） |
| **wechat-cli** | 已安装、已注册账号，`wechat-cli sessions --format json` 能出东西 |
| **一个 OpenAI 兼容的大模型 key** | DeepSeek / 通义 / 本地 ollama 都行；不配也能跑底册，但画像和回复都用不了 |
| Node + npm（可选） | 后台页面构建：任意较新的 LTS 就行。**OpenClaw 微信直连插件另外要 Node 24.16.0** —— `openclaw@2026.10.5` 的 engines 要求（nvm 默认不是 24.16 时要显式切过去） |

装 Python 依赖（`uv` 或 pip 都行）：

```bash
uv sync                    # 用 uv.lock，装进 .venv
# 或者
python -m venv .venv && .venv/bin/pip install wecom-aibot-python-sdk sqlite-vec
```

---

## 快速开始

```bash
# 1. 配置：复制模板，至少填 [llm] api_key
cp config.example.toml config.toml

# 2. 确认 wechat-cli 能读到数据
wechat-cli sessions --limit 3 --format json

# 3. 先灌一次聊天记录（不花钱，只读 wechat-cli）
.venv/bin/python -m src.interfaces.cli.sync_chats

# 4. 跑一轮日常任务：
#    底册 → 探测 → 拉消息 → 抽事实 → 灌记忆索引
.venv/bin/python -m src.main

# 5. 问一句"我该怎么回"
.venv/bin/python -m src.interfaces.cli.reply_cli 妈妈
```

**第一次跑会慢**：要先探测通讯录里每一个人"最后一条消息是几点的"（两千多人），
探一个存一个，中断了下次接着探。之后每天只处理新增和最近聊过的人。

后台页面（可选）：

```bash
cd web && npm install && npm run build && cd ..
.venv/bin/python -m src.interfaces.cli.dashboard_cli   # http://127.0.0.1:8763
```

没构建的话接口照样能用，浏览器只会看到一个 503 和上面那条构建命令。

---

## 配置（`config.toml`）

模板 `config.example.toml` 里每一项都有注释，这里只列"填不填、影响什么"。
`config.toml` **不进版本库**（`.gitignore`），key 只放这一份。

| 表 | 必填？ | 不填会怎样 |
| --- | --- | --- |
| `db_path` | 否 | 默认 `data/reply_agent.db`（`data/` 会自动建） |
| `[llm]` | **是** | 所有花钱的入口退 2；底册/探测/同步照常 |
| `[embedding]` | 否 | 记忆照用，只是退化成"按时间全塞进 prompt" |
| `[parser]` | 否 | 入口用死规则分流（"帮我回复 小红"这种仍认得）；**主 Agent 开着时这一格不调**（非回复句都归它，入口只留死规则） |
| `[amap]` | 否 | 旅游排行程退 2（离线自查可用 `--fake-map`） |
| `[wecom]` | 否 | 只有企业微信机器人入口需要（`wecom_cli`） |
| `[agent]` | 否 | 默认关；开了之后"要干活"的三类交给主 Agent 调度，入口路由退成纯规则 |

环境变量优先级更高，适合临时切换（`REPLY_AGENT_LLM_API_KEY` /
`REPLY_AGENT_EMBED_API_KEY` / `REPLY_AGENT_DB_PATH` 等，见 `config.example.toml` 开头）。

**多微信账号**：每个入口都支持 `--account 名字`，但**配置里没有这一格**。
wechat-cli 注册了多个账号时，定时任务默认用的是它的默认账号 —— 要用另一个，
得在 launchd 的 `ProgramArguments` 里手动补 `--account`。

---

## 入口一览

所有命令都在**项目根目录**执行（`src` 是命名空间包，必须 `-m` 方式跑）。

| 命令 | 干什么 | 花不花钱 |
| --- | --- | --- |
| `python -m src.main` | 日常一轮：底册 → 探测 → 拉消息 → 抽事实 → 灌索引 | **花**（抽事实 + 嵌入） |
| `rag_cli weekly --apply` | 每周一轮：同步 + 热度 + 渲关系卡和我的画像 | **花**（渲卡） |
| `sync_chats` | 手动同步会话/消息；`--backfill` 往过去补 | 不花 |
| `profile_cli refresh 某人` | 刷这个人的画像（当场渲卡） | 花 |
| `profile_cli show / list / who / pending` | 看已有画像、查名字、看谁在等你 | 不花 |
| `profile_cli refresh-user` | 立刻重渲「我的画像」 | 花 |
| `reply_cli 某人` | "这条我该怎么回"；`--said` 可以自己给那句话 | 花 |
| `reply_eval_cli 某人` | 拿已知答案量"猜下一句"准不准 | 花 |
| `travel_cli brief --contact 某人` | 只归纳偏好；加 `--evidence-only` 不调模型 | 花（`--evidence-only` 不花） |
| `travel_cli plan --contact 某人 --amap` | 排一次行程（地图必须显式选 `--amap` 或 `--fake-map`） | 花 |
| `bot_cli "帮我回复 小红"` | 假消息入口：完整走一遍分流和链路 | 花 |
| `wecom_cli` | 企业微信机器人（常驻，Ctrl-C 停） | 花 |
| `wechat_bridge` | OpenClaw 桥：stdin 收 JSON、stdout 出最终文（要 Node 24.16.0） | 花 |
| `dashboard_cli` | 本地只读后台页面 | 不花 |

退出码全项目一个口径：`0` 干成了；`1` 没接住的异常；`2` 没配 key（或没配机器人 /
地图凭证）；`3` 有 key 但调用全灭（失效 / 额度 / 模型名写错）或者一条消息都没拉到。

---

## 定时任务（launchd）

系统里挂两条（原件在 `launchd/`，装法见 `launchd/README.md`）：

| 什么时候 | 跑什么 |
| --- | --- |
| 每天 05:00 | `python -m src.main`（只抽事实和灌索引，**不写卡**） |
| 周一 04:00 | `rag_cli weekly --apply`（热度 + 渲关系卡 + 我的画像） |

两张 plist 里的路径（项目目录、`.venv/bin/python`、日志落点）**是写死的**，
换机器/换目录要改；`data/logs/` 要先建。

分工是刻意的：事实天天攒（便宜），卡一周渲一次（贵，且天天写只会换措辞）。
**我的画像**更慢：满 30 天才重写一版 —— 它写的是底色，不是这周发生了什么。

### 微信直连（OpenClaw，可选）

OpenClaw 的 `reply_dispatch` 钩子把微信单聊转给 `wechat_bridge`，不经过 OpenClaw
自己的模型。要求跟企业微信那条不一样：

- **Node 24.16.0**（`openclaw@2026.10.5` 的 engines 要求；nvm 默认不是 24.16 时
  要显式 `nvm use 24.16.0`，gateway 也钉死这个绝对路径）
- 插件调的是仓库的 `.venv/bin/python`，不碰系统 Python
- 安装走软链，`repoRoot` 必须显式 `openclaw config set`（插件运行时会被拷进
  `~/.openclaw/tmp/`，靠 `import.meta.url` 反推找不到仓库）；改完 `index.js` 要
  `openclaw gateway restart`

装法、排错和验收命令见 `integrations/openclaw-wechat/README.md`。

---

## 架构

```
domain          实体 + 纯规则（不 import 任何上层）
  ↑
application     ports（端口）/ use_cases（用例）/ dtos
  ↑
infrastructure  adapters（wechat-cli、大模型、高德）/ persistence（SQLite）/ rag / net（出网）
  ↑
interfaces      bot（入口壳）/ cli / web / wecom / stacks（组合根）/ views
```

开发侧有一道基于 AST 的架构隔离检查在守着这条链：旅游那几条模块不许被
回复链/主 Agent 链 import，domain 不许 import application。改分层时它会直接报错。

几条贯穿全项目的规矩：

- **模型只读事实，数字由代码算**：画像里的权重、趋势、预算都是代码算的，模型只写字。
- **拿不到就说拿不到**：营业时间/票价/预报地图没给就不写，报告里写"核不了"，
  不填一个像样的默认值。
- **后台记录的是"这一轮干了什么"**：`job_run` 按入口分 kind，`llm_call` 记每一次
  调用（含 prompt/响应原文）；出错没出错都要留一行。

---

## 目录

```
src/
  domain/           实体、规则（画像统计、RAG 生命周期、旅游校验的阈值…）
  application/      用例、端口、DTO
  infrastructure/   适配器（wechat-cli / LLM / 高德）、SQLite 仓储、向量库
  interfaces/
    bot/            入口壳 + 分流（Dispatcher）+ 各条链的"开栈→记账→说人话"
    cli/            全部命令行入口（详见 src/interfaces/cli/README.md）
    stacks/         组合根：每条链一个栈文件（把仓储、网关、模型客户端装到一起）；
                    daily.py 是唯一定时入口（launchd 经 python -m src.main 调它）
    web/            本地只读后台（API + 静态文件）
    wecom/          企业微信长连接入口
    views/          命令行/后台共用的文字渲染
launchd/            两张定时任务 plist + 装法
web/                React 后台页面（构建产物 web/dist 不进库）
integrations/       OpenClaw 微信插件（Node）
```

---

## 测试

离线 smoke 测试与内部决策记录不随本仓库发布；仓库里只保留应用代码与公开文档。
前端没有测试框架：改页面之后先用 `npm run build` 过类型，再用 esbuild +
`react-dom/server` 把要改的那一块真渲染成 HTML 核对一眼（临时脚本用完删掉，
不要提交）。

---

## 数据与隐私

- `data/`、`*.db` 都在 `.gitignore` 里 —— 聊天记录和画像**不进版本库**。
- `config.toml` 同样不进库；仓库里只有 `config.example.toml` 模板。
- 对微信是**只读**：只调 `wechat-cli` 的查询命令，不发消息、不点未读。
- 出网的只有模型/嵌入/高德/企业微信这几类调用；后台页面完全在本地读库。

---

## 边界（现在就是这样）

- **群聊不接话**：企业微信/桥收到的群消息直接忽略（回复建议和画像是给一对一用的）。
- **单机**：没有服务端、没有多用户；同一份 SQLite 给所有入口用。
- **RAG 有准入门槛**：连续四周都算"热"才进索引（连冷四周缩），不是聊过就进。
- **主 Agent 默认关**：不开就是"路由规则一次分到四条链之一"的老结构。
- **旅行排行程不替你订**：地图没有房态/余票，写"已订好/有房"会被校验器拦下。

---

## 文档在哪

| 想了解 | 看 |
| --- | --- |
| 所有命令、参数、每条链的细节 | `src/interfaces/cli/README.md`（最全） |
| 定时任务怎么装/停/看日志 | `launchd/README.md` |
| 后台页面怎么改、怎么本地看 | `web/README.md` |
| OpenClaw 微信插件 | `integrations/openclaw-wechat/README.md` |
