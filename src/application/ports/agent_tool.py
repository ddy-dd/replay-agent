# src/application/ports/agent_tool.py
"""子 Agent 在**主 Agent 眼里的样子** —— 一个工具。

主 Agent 不 import 任何一条链：它只认这三样（跟 `tool_loop` 的工具契约一致）：

    spec   —— OpenAI 那一套 {name, description, parameters}，循环会把它渲染进 prompt
    run()  —— 执行，回一段 json 字符串（跟地图/记忆的工具一个口径）
    digest —— **进上下文的摘要**（原文留在子 Agent 自己的 `job_run` 里）

所以"旅游 / 查记忆 / 写回复"三条链怎么实现、要不要开数据库、用哪家模型，
主 Agent 一概不知道 —— 换个实现、把某个子 Agent 换成假的，它一行都不用改。

**为什么这是端口而不是普通类**：工具是**入口层装的**（`interfaces/bot/agent_tools.py`，
它才允许同时 import 四条链），主 Agent 在 application 层。中间就靠这个 Protocol 隔开 ——
不隔着的话 application 会反过来依赖 interfaces，那层的方向就乱了。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class AgentTool(Protocol):
    """主 Agent 眼里的一个"子 Agent"（就是一个工具）。

    实现见 `interfaces/bot/agent_tools.py`（`TravelAgentTool` / `MemoryAgentTool` /
    `ReplyAgentTool`，以及给缓存加上一层的 `CachedAgentTool`）。
    """

    @property
    def spec(self) -> dict:
        """OpenAI 形状的函数声明（名字 / 说明 / 参数 schema）。"""

    def run(self, arguments: dict[str, object]) -> str:
        """执行一次，回一段 json 字符串。

        **不要抛异常**：错了就回 `{"error": "…"}`（让主 Agent 自己决定换法还是收手），
        跟 `tool_loop` 对工具的要求一致。
        """

    def digest(self, payload: str) -> str:
        """进主 Agent 上下文的那份摘要（**只给结论**，别把原始材料整段塞回去）。"""


__all__ = ["AgentTool"]
