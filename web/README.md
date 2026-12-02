# 后台管理前端（React + Vite）

后台那个页面是个正经的前端应用：**React 18 + Vite 6 + TypeScript**，跟
deepseek-harness 的 `apps/web` 同一套（它也是 `@vitejs/plugin-react` + vite + react18）。
样式是照搬那边 ui-theme 的 token（见 `src/styles/harness/README.md`）。

Python 那边（`src/interfaces/web/`）只做两件事：发 `/api/*` 的 JSON、把 `dist/`
发出去。**页面不再是后端拼字符串拼出来的。**

## 跑起来

```bash
# 第一次（或者改了前端之后）
cd web && npm install && npm run build

# 然后开服务（在项目根目录）
./.venv/bin/python -m src.interfaces.cli.dashboard_cli    # → http://127.0.0.1:8763
```

没构建的话浏览器打开只会看到一个 503，上面写着该跑哪条命令 —— 不会给一个白屏。

## 改前端时的两种跑法

| 跑法 | 命令 | 什么时候用 |
|---|---|---|
| 改一行看一行 | 一个终端跑 `python -m src.interfaces.cli.dashboard_cli`（8763），另一个跑 `cd web && npm run dev`（5173） | 调样式、调布局。**页面开 5173**，`/api` 由 Vite 代理到 8763（见 `vite.config.ts`） |
| 改完就完 | `npm run build`，页面开 8763 | 平时 |

两种跑法行为一致，因为前端代码里一律写相对路径 `/api/...`。

## 目录

```
index.html              挂载点（body 上的 data-ds-dark-theme 是深色开关，写在这儿避免首帧闪一下）
vite.config.ts          base: '/'（页面挂在 /contact/<会话> 两段路径上，相对路径会 404）+ dev 代理
src/main.tsx            入口，样式 import 顺序在这里（token 层在前）
src/App.tsx             路由表 + 左栏那份联系人清单（几条路由共用，只拉一次）
src/router.ts           六条地址自己认一下，不引 react-router
src/api.ts              五个接口 + 取数封装（出错就抛，不兜底成空数据）
src/types.ts            接口返回的形状，字段名跟 Python 那边一一对应
src/format.ts           数字/时间的显示格式化（时间只切片、不解析）
src/runs.ts             一轮任务读出来的那几件事（跑完没跑完、干成没干成、干了什么）
src/useAsync.ts         拉一次数据 + 重试
src/components/         外壳、基础件、调用行、柱状图、筛选表单、画像卡、diff、链路、一轮任务的报告（daily / reply / eval 各一份）
src/pages/              日志流 / 任务流水 / 某一轮任务 / 联系人列表 / 联系人详情 / 我的画像 / 找不到
src/styles/harness/     照搬过来的 token（别改，见那里的 README）
src/styles/app.css      页面自己的样式，只用 token，不写死颜色字号
```

`src/runs.ts` 跟别处不一样的一点：它读的是**某个入口自己那份报告**（`detail` 是原样存的
JSON，形状由 `kind` 决定）。它按 `kind` 分开认（`daily` / `reply` / `eval`），认不出来就
退回去显示原文 —— **不半猜半补**：半份报告也照样能算，算出来的是错的，而它看着是真的。
所以每加一个入口，那道闸门里得把它视图要碰的**每个字段**都列上（连数组里每个对象
都查）—— "少一个字段就当认不出"，比"少一个字段就显示成 undefined"好收拾。

同一页上还有两种**有意收手**（群聊不给建议、名字同时匹配到几个会话）—— 它们的
`error` 非空、但**不是炸了**：状态点是黄的，那句话说"没给建议"，不是"跑着炸了"。

## 几条不改的规矩

- **不装路由库、不装状态库、不装 UI 库**：六条地址、一份只读数据，`useState` 和
  `<a href>` 就够了。多一个依赖就多一处以后要跟着升的东西。
- **跳转一律整页刷新**（`<a href>`）：每个数字都来自一次 SQL 查询，省下的那点时间
  不值当，而刷新之后"地址栏就是真相"——复制、后退、重开，行为都跟直觉一致。
- **错误原样显示**：不把读库失败兜底成"今天没有调用"。零和一个故障，看着都是零。
- **时间字符串只切片不 `new Date()`**：`2026-10-14 22:31:05` 这种不带时区的串，
  不同浏览器解析出的结果不一样。
