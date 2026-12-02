# 照搬过来的样式层

这几份 CSS 是**原文拷贝**，不是我照着配色手写的（手抄一遍就等于引入一处对不上的
可能：值抄歪一位、某个 token 抄漏，页面上看不出，改起来又找不到出处）。

来源 `/Users/you/project/deepseek-harness`（MIT）：

| 这个文件 | 那边的出处 |
|---|---|
| `design-platform.css` | `packages/client/ui-theme/src/styles/design-platform.css` |
| `base.css` | `packages/client/ui-theme/src/styles/base.css` |
| `gradient-shadow-text.css` | `packages/client/ui-theme/src/styles/gradient-shadow-text.css` |
| `corner-shape.css` | `packages/client/ui-theme/src/styles/corner-shape.css` |
| `scrollbar.css` | `packages/client/ui-theme/src/styles/scrollbar.css` |
| `app-base.css` | `packages/client/web/src/base.css`（挂载默认值：字体、底色、表单控件继承字体） |

`design-platform.css` 里静态色阶和 light/dark 两套语义别名都在，一份没删。
我们在 `index.html` 上给 `<body>` 挂了 `data-ds-dark-theme`，所以实际生效的是深色那套。

**不要在这几个文件里改东西。** 想改样式写在 `../app.css` 里覆盖 —— 这样下次想
跟上游对齐，直接重新拷一遍就行（拷完 diff 一下就知道上游动了什么）。
