# src/infrastructure/adapters/llm/llm_adapter.py
"""OpenAI 兼容的模型客户端 —— 现在跑 DeepSeek，以后换本地模型只改配置。

只依赖标准库（urllib），不引入 http 客户端依赖：调用很轻，没必要为它加个包。

出网**只走 IPv4**（`src/infrastructure/net/ipv4_http.py`）：这台机器的 IPv6 出口会碰黑洞，
一条地址能白等 75 秒（见那个模块开头的实测）。

踩过的坑（服务商文档 + 社区实践，换模型时照着这份单子重新看一遍）：
- `response_format={"type":"json_object"}` 只保证**语法合法**，不保证符合我们的 schema，
  所以解析后必须逐字段兜底，永远不要相信它给的结构。
- 用 json 模式时 prompt 里必须出现 "json" 字样，否则模型可能一直吐空白 —— 这里做了兜底。
- 偶发返回空 content（重试）；`finish_reason=length` 是**被 max_tokens 截断**，
  要单独明确报错（重问一次也不会好，换来的只是同一个截断）。
- **有些模型完全不认 `temperature`**（kimi-k3 在 MaaS 网关上直接 400：
  `Parameter 'temperature'=0.3 is not supported`）。撞上就摘掉参数重发一次，
  这个客户端之后都不再带 —— 见 `_temperature_unsupported`。**不按模型名猜**：
  谁说了算听谁的，换一版名字也不会猜错。
- 思考类模型会把过程放在 reasoning_content，只取 message.content。
- **有些模型默认开着思考**：它先写一长段草稿再回答，草稿按输出 token 计费，
  而且跟回答抢 max_tokens（抽事实那档就是被它挤爆的）。请求里带
  `thinking: {"type": "disabled"}` 就能关，见 `thinking` 字段。
"""

from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Sequence
from dataclasses import dataclass, field

from src.application.ports.llm_call_log import PAYLOAD_LIMIT, CallRecord, LlmCallLog, clip
from src.application.ports.llm_client import LlmError, ToolCall, ToolTurn
from src.infrastructure.net import ipv4_http

###可以把思考的细节截取放进后台分析agent是怎么得出结论的
@dataclass
class OpenAiCompatibleLlmClient:
    """OpenAI 兼容的模型客户端。

    两条 HTTP 通道，由 `[llm] protocol` 选（**默认 chat，旧的完全不动**）：
    - `chat`：`POST /chat/completions`（`messages` + `tools`）；
    - `responses`：`POST /responses`（OpenAI 新协议；`instructions` / `input` /
      平铺的 `tools`）。

    **所有公开方法都跟着这个开关走**：`complete_json` / `complete_text` /
    `chat_with_tools` 在 `protocol=responses` 时自动走新通道 —— 业务代码和工具循环
    一行都不用改。哪天真不支持 `/chat/completions` 了，改 `[llm] protocol` 就行。
    """

    # **key 不写在这儿**：填 config.toml（那个文件不进版本库，这个进）。
    # 这个默认值只是"没配"的起点，`build_llm_client` 一律用 config.toml 的值。
    api_key: str = ""
    base_url: str = "https://api.deepseek.com"
    # Responses API（新协议）的地址。留空就从 `base_url` 推；配置里写了就用它。
    base_response_url: str = ""
    # 走哪套 HTTP 协议：`chat`（POST /chat/completions）或 `responses`（POST /responses）。
    # **所有调用一起切**（`[llm] protocol`）。留 `chat` 时新的那条通道完全不动。
    protocol: str = "chat"
    model: str = "deepseek-chat"
    timeout: int = 180
    max_tokens: int = 4096
    temperature: float = 0.2
    max_retries: int = 2
    json_mode: bool = True           # 服务端不支持时自动降级
    # 让不让模型"先打草稿再答"（请求里那个 `thinking` 字段）。
    #
    # 草稿就是模型在给答案之前先自己写的一段话（"让我看看这段对话……1. 对方在吃榴莲
    # 2. 对方说喜欢榴莲……"），写完才输出 json —— 做题打草稿那个意思。**不是我们让它
    # 写的**，是这家模型出厂就开着；对数学、多步推理确实有用。
    #
    # **这里默认关**，理由是从账上数出来的：开着时抽事实每次输出 1058 个 token，
    # 关掉是 419 —— 差价全在那页写完就丢的草稿上（草稿被我们截到 1362 字，真身更长，
    # 比回答的 json 中位 546 字还长）。而抽事实是整条链里量最大的一档，一轮 400 次；
    # 那 8 个"被 max_tokens 截断"的片段也是它 —— 草稿先把额度吃掉，json 没地方写，
    # 于是明明有事实的一段对话整段丢掉。抄原文这件事不吃「想」。
    #
    # 想开回来：config.toml 里 `[llm] thinking = true`。**开关只有那一个，不分档**。
    thinking: bool = False
    # 请求里到底要不要带那个 `thinking` 字段。**认不认看服务商**：有的一直带着
    # （草稿会抢 token），有的当成非法参数直接 400 拒掉 —— 那种就把这个开关关了。
    send_thinking: bool = True
    # 记账（给自己看跑了多少次、费了多少 token）
    calls: int = 0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    # 输入再拆成命中/未命中。**不是为了追命中率这个百分比** —— 命中的 token
    # 只是便宜（约全价的 1/4 ~ 1/10），真正的钱在"未命中的原始 token"上。
    # 拆开记是因为合在一起看不出钱花在哪一类调用上（抽事实？渲染卡？）。
    cache_hit_tokens: int = 0
    cache_miss_tokens: int = 0
    cache_reported: bool = False    # 这家接口到底报不报缓存，别把"没报"当"没命中"
    _json_mode_broken: bool = field(default=False, repr=False)
    # 这家模型**不认 `temperature`**（kimi-k3 在 MaaS 网关上直接 400：
    # "Parameter 'temperature'=0.3 is not supported"）。撞上一次就把这个开关记下来，
    # 之后所有调用都不再带它 —— 跟 `_json_mode_broken` 一个路子：**服务端说了算**，
    # 不靠"模型名白名单"猜（换一家/换一版名字就猜错了）。
    _temperature_unsupported: bool = field(default=False, repr=False)
    # 思考类模型这次吐的 `reasoning_content`（没有就是空串）。**只用来记流水**，
    # 解析永远只看 content —— 见 `_extract_content`。
    _last_reasoning: str = field(default="", repr=False)
    # 这一次的 `finish_reason`（`stop` / `length` / …）。`length` 表示输出被
    # max_tokens 截断 —— 那不是"模型没按格式回"，要单独说清楚（2026-11-02）。
    _last_finish_reason: str = field(default="", repr=False)
    # 每次调用的流水账（后台管理要看）。**旁路**：写失败只打一行 stderr，绝不影响调用。
    call_log: "LlmCallLog | None" = field(default=None, repr=False)
    log_payload: bool = True        # 要不要连 prompt / 响应原文一起留（默认全文，不截）

    # ---- 端口实现 ----

    def complete_json(
        self,
        *,
        system: str,
        user: str,
        max_tokens: int = 0,
        temperature: float | None = None,
        purpose: str = "",
        retry_invalid: bool = True,
    ) -> dict:
        """要一段 json。`retry_invalid=False` 时**不合法就当场放弃** ——
        解析命令那一档只要 3 秒预算，没时间再问一趟（失败了直接走死规则）。"""
        if self.protocol == "responses":
            # 切到新协议时**所有调用一起切**（不只是工具那条）—— 见 `[llm] protocol`
            return self.complete_json_responses(
                system=system, user=user, max_tokens=max_tokens,
                temperature=temperature, purpose=purpose,
                retry_invalid=retry_invalid,
            )
        want_json = "json" in f"{system} {user}".lower()
        text = self._chat(
            system, user,
            max_tokens=max_tokens or self.max_tokens,
            # **`None` 才是"没指定"**：显式传 0.0（要可复现）必须原样用 0.0。
            # 以前写的是 `temperature or self.temperature`，0.0 是假值，被换成了 0.2。
            temperature=self.temperature if temperature is None else temperature,
            json_mode=self.json_mode and want_json,
            purpose=purpose,
        )
        try:
            return self._parse_json(text)
        except LlmError:
            if not retry_invalid:
                raise
            # 再给一次机会：明确要求"只输出 json"
            retry_user = f"{user}\n\n上一次的返回不是合法 json。这次只输出 json 本身，不要任何解释、不要 markdown 代码块。"
            text = self._chat(
                system, retry_user,
                max_tokens=max_tokens or self.max_tokens,
                temperature=0.0,
                json_mode=self.json_mode and want_json,
                purpose=f"{purpose}:retry",
            )
            return self._parse_json(text)

    # ---- 工具那一轮（原生 function calling，2026-11-12）----

    def chat_with_tools(
        self,
        *,
        messages: Sequence[dict],
        tools: Sequence[dict],
        max_tokens: int = 0,
        temperature: float | None = None,
        purpose: str = "",
    ) -> ToolTurn:
        """发一轮工具对话：`messages` 原样发，`tools` 走 `tools=` 字段。

        **解析**：`choices[0].message` 里 `content` 是最终答案（或者空），
        `tool_calls[]` 是模型要调的工具。两个都有时都交回去 —— 有的模型会一边
        说一句一边调工具，循环那边认 `calls` 优先。

        **参数解析放在这里**（不是循环里）：各家给的 `arguments` 都是一段 json
        字符串，读坏了就在 `ToolCall.error` 里说清楚，循环用它回一句错误，而
        不是把整轮作废。`raw_arguments` 原样留着，下一轮 assistant 消息要用它。
        """
        if self.protocol == "responses":
            # 同一条循环、同一份 chat 风格 messages；翻译成新协议是适配器的事
            return self._chat_tools_responses(
                messages=messages, tools=tools, max_tokens=max_tokens,
                temperature=temperature, purpose=purpose,
            )
        self._last_reasoning = ""
        self._last_finish_reason = ""
        if not self.api_key:
            raise LlmError(
                "缺少 API key：填 config.toml 的 [llm] api_key，"
                "或设环境变量 REPLY_AGENT_LLM_API_KEY"
            )

        payload: dict = {
            "model": self.model,
            "messages": list(messages),
            "max_tokens": max_tokens or self.max_tokens,
            "stream": False,
        }
        if not self._temperature_unsupported:
            payload["temperature"] = (
                self.temperature if temperature is None else temperature
            )
        if tools:
            payload["tools"] = list(tools)
            payload["tool_choice"] = "auto"
        if not self.thinking and self.send_thinking:
            # 跟 `_chat_raw` 一个口径：草稿按输出 token 收钱，还跟答案抢额度
            payload["thinking"] = {"type": "disabled"}

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        before = self._counters()
        started = time.monotonic()
        logged_prompt = json.dumps(payload, ensure_ascii=False)
        last_error: Exception | None = None

        for attempt in range(self.max_retries + 1):
            try:
                data = self._post(body, headers)
            except _Retryable as e:
                last_error = e
                if attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                continue
            except LlmError as e:
                if _is_temperature_error(e) and "temperature" in payload:
                    # 这家不认 temperature：摘掉再来，之后所有调用都不带
                    self._temperature_unsupported = True
                    payload.pop("temperature", None)
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    logged_prompt = json.dumps(payload, ensure_ascii=False)
                    last_error = e
                    continue
                last_error = e
                break

            text = self._extract_content(data)
            if self._last_finish_reason == "length":
                # 截断不是"模型不会调工具"：同样的 max_tokens 重问也只是同一个截断
                raise LlmError(
                    f"输出被 max_tokens 截断（{purpose or 'tools'}，finish_reason=length）："
                    "模型没写完就停了 —— 调大这一类调用的 max_tokens，别当格式错误重问"
                )
            calls = _tool_calls(_assistant_message(data).get("tool_calls"))
            if text or calls:
                self._log_call(
                    purpose, before, started, ok=True, system="", user="",
                    prompt_text=logged_prompt,
                    # 工具轮常常没有正文；只记 text 的话后台看到的是"（空）"，
                    # 可它明明调了工具 —— 把调用也按行写进去。
                    response=_with_tool_calls(text, calls),
                    reasoning=self._last_reasoning,
                )
                return ToolTurn(text=text, calls=calls,
                                finish_reason=self._last_finish_reason)
            last_error = LlmError("模型返回了空内容")
            if attempt < self.max_retries:
                time.sleep(1.0)

        self._log_call(
            purpose, before, started, ok=False, system="", user="",
            prompt_text=logged_prompt, error=str(last_error or "没有拿到响应"),
        )
        raise LlmError(f"调用失败（{purpose or 'tools'}）: {last_error}")

    # ---- Responses API（新协议，2026-11-12 加；老的 /chat/completions 一概不动）----

    def post_responses(self, payload: dict, *, purpose: str = "responses") -> dict:
        """POST 一次 `POST /responses`，返回**归一化后的字典**。

        `payload` 按 OpenAI Responses API 的形状写（`model` / `input` / `instructions`
        / `text` / `reasoning` / `max_output_tokens` …），这里只补 `model` 和
        `stream=False` 两个默认值。**老的 `complete_json` / `complete_text` 不受影响**。

        返回的字典（新响应的 `output` / `usage` 已经翻译成这套字段）：

            {
              "text": 所有 output_text 拼起来（没有就是空串）,
              "reasoning": 思维链（reasoning_text 拼起来；没有就是空串）,
              "function_calls": [{"call_id", "name", "arguments"} ...],
              "status": "completed" / "incomplete" / "failed",
              "incomplete_reason": "max_output_tokens" / "content_filter" / "",
              "model": 服务端回的模型名（没回就用配置里的）,
              "usage": {"input_tokens", "output_tokens", "total_tokens",
                        "cached_tokens", "reasoning_tokens"},
            }

        **模型名字段在 Responses API 里挪了位置**：`tools` 的 `name/parameters` 在工具
        对象顶层（不是包在 `function` 里）；`function_call` 是独立的 output item，
        不是 `message.tool_calls`；用量叫 `input_tokens` / `output_tokens`，缓存
        在 `input_tokens_details.cached_tokens`。解析都集中在 `_extract_responses`。
        """
        if not self.api_key:
            raise LlmError(
                "缺少 API key：填 config.toml 的 [llm] api_key，"
                "或设环境变量 REPLY_AGENT_LLM_API_KEY"
            )
        body_payload = dict(payload)
        body_payload.setdefault("model", self.model)
        body_payload.setdefault("stream", False)
        body = json.dumps(body_payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }
        before = self._counters()
        started = time.monotonic()
        logged_prompt = json.dumps(body_payload, ensure_ascii=False)
        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                data = self._post_to(self._responses_endpoint(), body, headers)
            except _Retryable as e:
                last_error = e
                if attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                continue
            except LlmError as e:
                if _is_temperature_error(e) and "temperature" in body_payload:
                    self._temperature_unsupported = True
                    body_payload.pop("temperature", None)
                    body = json.dumps(body_payload, ensure_ascii=False).encode("utf-8")
                    logged_prompt = json.dumps(body_payload, ensure_ascii=False)
                    last_error = e
                    continue
                last_error = e
                break

            parsed = self._extract_responses(data)
            # **有文本或有函数调用都算这次拿到了东西**：纯函数调用的响应没有 text，
            # 不能当成"空内容"重试 —— 那会把模型想调工具的那一轮白白丢掉。
            if parsed["text"] or parsed["function_calls"]:
                self._log_call(
                    purpose, before, started, ok=True, system="", user="",
                    prompt_text=logged_prompt,
                    response=_with_tool_calls(parsed["text"], parsed["function_calls"]),
                    reasoning=parsed["reasoning"],
                )
                return parsed
            last_error = LlmError("模型返回了空内容")
            if attempt < self.max_retries:
                time.sleep(1.0)   # 上游偶发返回空内容，等一下再来

        self._log_call(
            purpose, before, started, ok=False, system="", user="",
            prompt_text=logged_prompt, error=str(last_error or "没有拿到响应"),
        )
        raise LlmError(f"调用失败（{purpose or 'responses'}）: {last_error}")

    def complete_json_responses(
        self,
        *,
        system: str,
        user: str,
        max_tokens: int = 0,
        temperature: float | None = None,
        purpose: str = "",
        retry_invalid: bool = True,
    ) -> dict:
        """用 Responses API 要一段 json（新协议；老方法原样保留）。

        跟 `complete_json` 的区别只在 HTTP 那一层：这里发的是 `instructions` +
        `input`，JSON 模式写在 `text.format`，关思考用 `reasoning.effort = none`。
        解析仍是同一个 `_parse_json`。
        """
        payload: dict = {
            "instructions": system,
            "input": user,
            "max_output_tokens": max_tokens or self.max_tokens,
            "text": {"format": {"type": "json_object"}},
        }
        if not self._temperature_unsupported:
            payload["temperature"] = self.temperature if temperature is None else temperature
        if not self.thinking and self.send_thinking:
            # Responses API 用 `reasoning.effort` 控制思考：none = 关。
            payload["reasoning"] = {"effort": "none"}

        parsed = self.post_responses(payload, purpose=purpose)
        if self._last_finish_reason == "length":
            raise LlmError(
                f"输出被 max_output_tokens 截断（{purpose or 'responses'}）："
                "模型没写完就停了 —— 调大 max_output_tokens，别当格式错误重问"
            )
        try:
            return self._parse_json(parsed["text"])
        except LlmError:
            if not retry_invalid:
                # 解析命令那一档只要 3 秒预算（跟 `complete_json` 一个口径）
                raise
            # 跟 `complete_json` 一样给一次机会：只输出 json。
            retry = dict(payload)
            retry["input"] = (
                f"{user}\n\n上一次的返回不是合法 json。"
                "这次只输出 json 本身，不要任何解释、不要 markdown 代码块。"
            )
            retry["temperature"] = 0.0
            parsed = self.post_responses(retry, purpose=f"{purpose}:retry")
            return self._parse_json(parsed["text"])

    def _chat_tools_responses(
        self,
        *,
        messages: Sequence[dict],
        tools: Sequence[dict],
        max_tokens: int,
        temperature: float | None,
        purpose: str,
    ) -> ToolTurn:
        """`chat_with_tools` 的 Responses API 版：**同一份 chat 风格 messages**，
        在这里翻译成 `instructions` / `input` / 平铺的 `tools`。

        循环一个字的差别都不用有（它只看 `ToolTurn`）—— 这正是 `[llm] protocol`
        能"随时切"的原因。
        """
        if not self.api_key:
            raise LlmError(
                "缺少 API key：填 config.toml 的 [llm] api_key，"
                "或设环境变量 REPLY_AGENT_LLM_API_KEY"
            )
        instructions, items = _responses_input(messages)
        payload: dict = {
            "model": self.model,
            "input": items,
            "max_output_tokens": max_tokens or self.max_tokens,
            "stream": False,
        }
        if instructions:
            payload["instructions"] = instructions
        if tools:
            payload["tools"] = _responses_tool_specs(tools)
            payload["tool_choice"] = "auto"
        if not self._temperature_unsupported:
            payload["temperature"] = (
                self.temperature if temperature is None else temperature
            )
        if not self.thinking and self.send_thinking:
            payload["reasoning"] = {"effort": "none"}

        parsed = self.post_responses(payload, purpose=purpose)
        if self._last_finish_reason == "length":
            raise LlmError(
                f"输出被 max_output_tokens 截断（{purpose or 'tools'}）："
                "模型没写完就停了 —— 调大这一类调用的 max_output_tokens"
            )
        return ToolTurn(
            text=parsed["text"],
            calls=tuple(_responses_tool_calls(parsed["function_calls"])),
            finish_reason=self._last_finish_reason,
        )

    @staticmethod
    def _parse_json(text: str) -> dict:
        cleaned = (text or "").strip()
        if cleaned.startswith("```"):     # 防御性去掉 markdown 代码块
            # 三种写法都要认（2026-11-02）：```json\n{...}\n```、
            # ```json{...}```（单行、围栏后没有换行）、```\n{...}\n```。
            # 以前按"围栏后必须有换行"切，单行那种会被清成空串 → 白重试一次。
            body = cleaned[3:]
            if body[:4].lower() == "json":
                body = body[4:]
            cleaned = body.split("```", 1)[0].strip()
        cleaned = cleaned.strip().rstrip("`").strip()
        try:
            data = json.loads(cleaned)
        except json.JSONDecodeError as e:
            raise LlmError(f"模型返回不是合法 json: {e}; 原文前 200 字: {text[:200]!r}") from e
        if isinstance(data, list):
            # **模型偶尔把里面的内容直接端上来**（2026-10-23 qwen3.8-flash 真跑：
            # 工具轮本该回 `{"action":"tool","calls":[…]}`，它只回了 `[{...}, {...}]`）。
            # 两种"少套了一层"都认：
            #   ① 数组里只有一个对象 → 那就是它想给的那个对象；
            #   ② 数组里每项都有 name/arguments → 那就是一份调用列表。
            # **只认这两种**，别的一律当格式不对 —— 不然"什么都收"会把错的东西吃进去。
            items = [item for item in data if isinstance(item, dict)]
            if len(data) == 1 and items:
                return items[0]
            if items and len(items) == len(data) and all(
                "name" in item and "arguments" in item for item in items
            ):
                return {"calls": items}
            raise LlmError(f"期望 json 对象，得到一个 {len(data)} 项的数组；原文前 200 字: {text[:200]!r}")
        if not isinstance(data, dict):
            raise LlmError(f"期望 json 对象，得到 {type(data).__name__}")
        return data

    def _endpoint(self) -> str:
        base = self.base_url.rstrip("/")
        if base.endswith("/chat/completions"):
            return base
        return f"{base}/chat/completions"

    def _responses_endpoint(self) -> str:
        """Responses API 的地址。

        优先用配置里的 `[llm] base_response_url`（有些网关两个接口不在同一路径）；
        留空就从 `base_url` 推：`/chat/completions` 换成 `/responses`，写到 `/v1`
        就补 `/responses`，已经写到 `/responses` 就直接用。
        """
        base = (self.base_response_url or self.base_url).rstrip("/")
        if base.endswith("/chat/completions"):
            return base[: -len("/chat/completions")] + "/responses"
        if base.endswith("/responses"):
            return base
        return f"{base}/responses"

    def _chat(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int,
        temperature: float,
        json_mode: bool,
        purpose: str,
    ) -> str:
        """一次调用，顺带记一笔账。

        **账是旁路**：记不上就往 stderr 说一声，照样把结果交回去。
        这次花了多少 = 计数器前后之差（`_chat_raw` 内部的重试也算进来，
        所以"花了多少"就是接口真扣了多少）。
        """
        before = self._counters()
        started = time.monotonic()
        try:
            text = self._chat_raw(
                system, user, max_tokens=max_tokens, temperature=temperature,
                json_mode=json_mode, purpose=purpose,
            )
        except LlmError as e:
            self._log_call(purpose, before, started, ok=False, error=str(e),
                           system=system, user=user)
            raise
        self._log_call(purpose, before, started, ok=True, system=system, user=user,
                       response=text, reasoning=self._last_reasoning)
        return text

    def _counters(self) -> tuple[int, int, int, int]:
        return (self.prompt_tokens, self.completion_tokens,
                self.cache_hit_tokens, self.cache_miss_tokens)

    def _log_call(
        self,
        purpose: str,
        before: tuple[int, int, int, int],
        started: float,
        *,
        ok: bool,
        system: str,
        user: str,
        response: str = "",
        error: str = "",
        reasoning: str = "",
        prompt_text: str | None = None,
    ) -> None:
        if self.call_log is None:
            return
        prompt, completion, hit, miss = self._counters()
        logged_prompt = logged_response = ""
        if self.log_payload:
            # 工具循环传的是整段消息数组；老的两段式调用仍然按 system/user 拼。
            logged_prompt = clip(
                prompt_text if prompt_text is not None
                else f"[system]\n{system}\n\n[user]\n{user}"
            )
            logged_response = clip(_with_reasoning(response, reasoning) or
                                   (f"（这次没成功）{error}" if error else ""))
        try:
            self.call_log.record(
                CallRecord(
                    purpose=purpose or "llm",
                    model=self.model,
                    prompt_tokens=prompt - before[0],
                    completion_tokens=completion - before[1],
                    cache_hit_tokens=hit - before[2],
                    cache_miss_tokens=miss - before[3],
                    elapsed_ms=int((time.monotonic() - started) * 1000),
                    ok=ok,
                    error=error,
                    prompt=logged_prompt,
                    response=logged_response,
                )
            )
        except Exception as e:  # noqa: BLE001 —— 故意的：记账坏了只能忍着，不能带走这次调用
            print(f"[记账失败] 调用没受影响，但这次流水没记上：{e}", file=sys.stderr)

    def _chat_raw(
        self,
        system: str,
        user: str,
        *,
        max_tokens: int,
        temperature: float,
        json_mode: bool,
        purpose: str,
    ) -> str:
        self._last_reasoning = ""       # 上一次的思考不许粘到这一次的流水上
        self._last_finish_reason = ""
        if not self.api_key:
            raise LlmError(
                "缺少 API key：填 config.toml 的 [llm] api_key，"
                "或设环境变量 REPLY_AGENT_LLM_API_KEY"
            )

        payload: dict = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "max_tokens": max_tokens,
            "stream": False,
        }
        if not self._temperature_unsupported:
            payload["temperature"] = temperature
        if json_mode and not self._json_mode_broken:
            payload["response_format"] = {"type": "json_object"}
        if not self.thinking and self.send_thinking:
            # 关掉草稿。探过：带这个字段时输出从 256（顶到上限、content 还空着）
            # 掉到 5 个 token，直接就是 json；不带就是默认开着。
            payload["thinking"] = {"type": "disabled"}

        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = {
            "Content-Type": "application/json",
            "Authorization": f"Bearer {self.api_key}",
        }

        last_error: Exception | None = None
        for attempt in range(self.max_retries + 1):
            try:
                data = self._post(body, headers)
            except _Retryable as e:
                last_error = e
                if json_mode and not self._json_mode_broken and "response_format" in str(e):
                    # 服务端不认 response_format：摘掉它再试一次（本地模型常见）
                    self._json_mode_broken = True
                    payload.pop("response_format", None)
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    continue
                if attempt < self.max_retries:
                    time.sleep(1.5 * (attempt + 1))
                continue
            except LlmError as e:
                if _is_temperature_error(e) and "temperature" in payload:
                    # 这家不认 temperature（kimi-k3）：摘掉再来，之后所有调用都不带
                    self._temperature_unsupported = True
                    payload.pop("temperature", None)
                    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    last_error = e
                    continue
                last_error = e
                break

            content = self._extract_content(data)
            if content and self._last_finish_reason == "length":
                # **被 max_tokens 截断**（2026-11-02）：以前当成"返回了内容"直接交出去，
                # 到解析那一步才炸，报的是「不是合法 json」—— 看起来像模型不会写 json，
                # 实际是额度不够。重问一次也不会好（同样的 max_tokens），所以直接说清楚。
                raise LlmError(
                    f"输出被 max_tokens 截断（{purpose or 'llm'}，finish_reason=length）："
                    "模型没写完就停了 —— 调大这一类调用的 max_tokens，别当格式错误重问"
                )
            if content:
                return content

            last_error = LlmError("模型返回了空内容")
            if attempt < self.max_retries:
                time.sleep(1.0)   # 上游偶发返回空内容，等一下再来

        raise LlmError(f"调用失败（{purpose or 'llm'}）: {last_error}")

    def _post(self, body: bytes, headers: dict) -> dict:
        return self._post_to(self._endpoint(), body, headers)

    def _post_to(self, url: str, body: bytes, headers: dict) -> dict:
        """POST 到指定地址 —— 老的 chat/completions 和新的 responses 共用这一套错误处理。"""
        request = urllib.request.Request(
            url, data=body, headers=headers, method="POST"
        )
        try:
            with ipv4_http.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace")[:400]
            message = f"HTTP {e.code}: {detail}"
            if "response_format" in detail:
                raise _Retryable(message) from e
            if e.code in (408, 409, 429) or e.code >= 500:
                raise _Retryable(message) from e
            raise LlmError(f"HTTP {e.code}: {detail}") from e
        except (urllib.error.URLError, TimeoutError) as e:
            raise _Retryable(f"网络错误: {e}") from e

        try:
            data = json.loads(raw)
        except json.JSONDecodeError as e:
            raise LlmError(f"响应不是合法 json: {raw[:200]!r}") from e
        if isinstance(data, dict) and data.get("error"):
            raise LlmError(f"接口返回错误: {data['error']}")
        return data

    def _extract_content(self, data: dict) -> str:
        """读 `choices[0].message`：**解析只看 content**，思考顺手记进流水。

        思考类模型把过程放在 `reasoning_content`（有的实现叫 `reasoning`）：
        它**不是答案**，只在后台给人看"它是怎么得出结论的"（见模块头）。
        以前这两样是 `_extract_message` 一起读的，那个函数是给原生工具轮用的、
        2026-10-23 删了 —— 顺手读的那句得搬过来，不然流水的思考会**悄悄变空**。
        """
        choices = data.get("choices")
        if not isinstance(choices, list) or not choices:
            return ""
        first = _first_choice(data)
        message = _assistant_message(data)
        self._last_finish_reason = str(first.get("finish_reason") or "")
        self._last_reasoning = str(
            message.get("reasoning_content") or message.get("reasoning") or ""
        )
        # 这一趟的用量也在这儿结账（**删那段工具轮代码时把这几行一起带走过一次**，
        # 结果是流水上的 token 全变 0 —— 这种"账变零"测不出来，只能靠 smoke 盯）
        usage = data.get("usage") or {}
        self.calls += 1
        prompt = int(usage.get("prompt_tokens") or 0)
        self.prompt_tokens += prompt
        self.completion_tokens += int(usage.get("completion_tokens") or 0)
        self._record_cache(usage, prompt)
        return str(message.get("content") or "")

    def _extract_responses(self, data: dict) -> dict:
        """读 Responses API 的 `output` / `usage`，翻译成同一套内部字段。

        **跟 `/chat/completions` 的差别**（解析的时候就按新形状来，别拿老代码套）：
        - 文本在 `output[]` 里 `type=message` 的 `content[]`，每块是 `output_text`；
        - 思维链是独立的 `type=reasoning` item，内容块叫 `reasoning_text`；
        - 函数调用是独立的 `type=function_call` item（`call_id` / `name` / `arguments`），
          不在 `message.tool_calls` 里；
        - 用量叫 `input_tokens` / `output_tokens`，缓存命中在
          `input_tokens_details.cached_tokens`；
        - 截断看 `status=incomplete` + `incomplete_details.reason=max_output_tokens`。
        """
        text_parts: list[str] = []
        reasoning_parts: list[str] = []
        calls: list[dict] = []
        output = data.get("output")
        if isinstance(output, list):
            for item in output:
                if not isinstance(item, dict):
                    continue
                kind = item.get("type")
                if kind == "message":
                    content = item.get("content")
                    if isinstance(content, list):
                        for part in content:
                            if isinstance(part, dict) and part.get("type") == "output_text":
                                text_parts.append(str(part.get("text") or ""))
                elif kind == "reasoning":
                    content = item.get("content")
                    if isinstance(content, list):
                        for part in content:
                            if isinstance(part, dict) and part.get("type") == "reasoning_text":
                                reasoning_parts.append(str(part.get("text") or ""))
                elif kind == "function_call":
                    arguments = item.get("arguments")
                    if not isinstance(arguments, str):
                        # 文档说 arguments 是 json 字符串；有的实现直接给对象 —— 都收。
                        arguments = (
                            json.dumps(arguments, ensure_ascii=False)
                            if arguments is not None else ""
                        )
                    calls.append({
                        "call_id": str(item.get("call_id") or ""),
                        "name": str(item.get("name") or ""),
                        "arguments": arguments,
                    })

        status = str(data.get("status") or "")
        incomplete = data.get("incomplete_details")
        reason = str(incomplete.get("reason") or "") if isinstance(incomplete, dict) else ""
        self._last_reasoning = "\n".join(part for part in reasoning_parts if part)
        self._last_finish_reason = "length" if reason == "max_output_tokens" else ""

        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        prompt = int(usage.get("input_tokens") or 0)
        completion = int(usage.get("output_tokens") or 0)
        self.calls += 1
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        details = usage.get("input_tokens_details")
        cached = details.get("cached_tokens") if isinstance(details, dict) else None
        # 复用老协议的命中/未命中拆分；`cached_tokens` 缺省 = 这家没报缓存。
        adapted = (
            {"prompt_tokens_details": {"cached_tokens": cached}}
            if cached is not None else {}
        )
        self._record_cache(adapted, prompt)
        output_details = usage.get("output_tokens_details")
        reasoning_tokens = (
            int(output_details.get("reasoning_tokens") or 0)
            if isinstance(output_details, dict) else 0
        )
        return {
            "text": "".join(text_parts),
            "reasoning": self._last_reasoning,
            "function_calls": calls,
            "status": status,
            "incomplete_reason": reason,
            "model": str(data.get("model") or self.model),
            "usage": {
                "input_tokens": prompt,
                "output_tokens": completion,
                "total_tokens": int(usage.get("total_tokens") or 0),
                "cached_tokens": int(cached or 0),
                "reasoning_tokens": reasoning_tokens,
            },
        }

    def _record_cache(self, usage: dict, prompt: int) -> None:
        """把这次的 prompt_tokens 拆成命中 / 未命中两份。

        最容易搞错的一点：**`prompt_tokens` 是含命中在内的总数，不是"未命中"**。
        所以未命中 = prompt_tokens - 命中，不是直接抄 prompt_tokens。

        字段名各家不一样，按优先级找：
        - 一家：`prompt_cache_hit_tokens` / `prompt_cache_miss_tokens`
        - OpenAI 那一挂（含多数兼容实现）：`prompt_tokens_details.cached_tokens`
        一个都没有，就说明这家不报缓存 —— 只能整个算作未命中，并**标记成"不报"**，
        免得界面上显示出一个假的 0% 命中率（本地模型就是这种情况）。
        """
        hit = usage.get("prompt_cache_hit_tokens")
        miss = usage.get("prompt_cache_miss_tokens")
        if hit is None:
            details = usage.get("prompt_tokens_details")
            if isinstance(details, dict):
                hit = details.get("cached_tokens")
        if hit is None and miss is None:
            self.cache_miss_tokens += prompt
            return

        hit_count = int(hit or 0)
        self.cache_reported = True
        self.cache_hit_tokens += hit_count
        self.cache_miss_tokens += int(miss) if miss is not None else max(prompt - hit_count, 0)


def _is_temperature_error(error: Exception) -> bool:
    """这家是不是在说"我不认 temperature"。

    kimi-k3（MaaS 网关上）真跑回来的原话：
    `Parameter 'temperature'=0.3 is not supported for kimi-k3 model.`
    认出这一句就把参数摘掉重发 —— **不按模型名猜**，谁说了算听谁的。
    """
    text = str(error).lower()
    return "temperature" in text and (
        "not supported" in text or "unsupported" in text
    )


def _first_choice(data: dict) -> dict:
    choices = data.get("choices")
    if not isinstance(choices, list) or not choices:
        return {}
    return choices[0] if isinstance(choices[0], dict) else {}


def _assistant_message(data: dict) -> dict:
    message = _first_choice(data).get("message")
    return message if isinstance(message, dict) else {}


def _tool_call(call_id: str, name: str, raw_arguments: object) -> ToolCall:
    """把（id, 名字, 参数原文）读成 `ToolCall`。**参数读坏了不抛**。"""
    if not isinstance(raw_arguments, str):
        raw_arguments = (
            json.dumps(raw_arguments, ensure_ascii=False)
            if raw_arguments is not None else ""
        )
    error = ""
    try:
        parsed = json.loads(raw_arguments) if raw_arguments.strip() else {}
    except json.JSONDecodeError:
        parsed, error = {}, "参数不是合法 json"
    if not error and not isinstance(parsed, dict):
        parsed, error = {}, "参数不是 json 对象"
    return ToolCall(
        call_id=call_id,
        name=name,
        arguments=parsed if isinstance(parsed, dict) else {},
        raw_arguments=raw_arguments,
        error=error,
    )


def _tool_calls(raw: object) -> tuple[ToolCall, ...]:
    """把 `message.tool_calls` 读成 `ToolCall`。**坏项丢掉**（不硬塞一个空名字）。

    `arguments` 各家都给一段 json 字符串；有的实现直接给对象 —— 两种都收。
    解析失败不抛：记在 `error` 里，让循环回模型一句"参数不是合法 json"。
    """
    if not isinstance(raw, list):
        return ()
    out: list[ToolCall] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        function = item.get("function")
        function = function if isinstance(function, dict) else {}
        name = str(function.get("name") or "").strip()
        if not name:
            continue
        out.append(_tool_call(
            str(item.get("id") or ""), name, function.get("arguments")
        ))
    return tuple(out)


def _responses_input(
    messages: Sequence[dict],
) -> tuple[str, list[dict]]:
    """chat 风格的 `messages` →（`instructions`, `input[]`）。

    - 第一条 system 进 `instructions`（新协议把它单独拎出来）；
    - user → `{"role": "user", "content": "…"}`；
    - assistant + `tool_calls` → 一条条 `function_call` item；
    - `role=tool` → `function_call_output`（**`call_id` 必须对得上**）。
    """
    instructions = ""
    items: list[dict] = []
    for message in messages:
        role = message.get("role")
        if role == "system":
            if not instructions:
                instructions = str(message.get("content") or "")
            continue
        if role == "user":
            items.append({
                "role": "user",
                "content": str(message.get("content") or ""),
            })
            continue
        if role == "assistant":
            text = str(message.get("content") or "")
            if text:
                items.append({
                    "role": "assistant",
                    "content": [{"type": "output_text", "text": text}],
                })
            raw_calls = message.get("tool_calls")
            for call in raw_calls if isinstance(raw_calls, list) else []:
                if not isinstance(call, dict):
                    continue
                function = call.get("function")
                function = function if isinstance(function, dict) else {}
                items.append({
                    "type": "function_call",
                    "call_id": str(call.get("id") or ""),
                    "name": str(function.get("name") or ""),
                    "arguments": str(function.get("arguments") or ""),
                })
            continue
        if role == "tool":
            items.append({
                "type": "function_call_output",
                "call_id": str(message.get("tool_call_id") or ""),
                "output": str(message.get("content") or ""),
            })
    return instructions, items


def _responses_tool_specs(tools: Sequence[dict]) -> list[dict]:
    """`spec` 形状（`{type, function:{…}}`）→ Responses 的**平铺**形状。"""
    out: list[dict] = []
    for tool in tools:
        if not isinstance(tool, dict):
            continue
        function = tool.get("function") if isinstance(tool.get("function"), dict) else {}
        out.append({
            "type": "function",
            "name": function.get("name"),
            "description": function.get("description"),
            "parameters": function.get("parameters"),
        })
    return out


def _responses_tool_calls(raw: object) -> list[ToolCall]:
    """`_extract_responses` 归一化后的 `function_calls` → `ToolCall`。"""
    if not isinstance(raw, list):
        return []
    out: list[ToolCall] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        out.append(_tool_call(
            str(item.get("call_id") or ""), name, item.get("arguments")
        ))
    return out


def _with_tool_calls(text: str, calls: object) -> str:
    """把这次要调的工具按行写进流水的那段 response。

    工具轮常常没有正文（`content` 是空的）—— 只记 text 的话，后台看到的是
    "（空）"，可它明明调了三个工具。人要看的是"它想干什么"，所以摆成人话：

        [工具调用]
        - search_poi {"keywords": "西湖", "city": "杭州"}

    **不放 JSON 大块**：这一段是给人扫一眼的，参数原样那一串已经是 json 了。
    """
    lines: list[str] = []
    items = calls if isinstance(calls, (list, tuple)) else []
    for call in items:
        if isinstance(call, dict):
            name = str(call.get("name") or "")
            arguments = call.get("arguments")
        else:
            name = str(getattr(call, "name", "") or "")
            arguments = getattr(call, "raw_arguments", "") or getattr(call, "arguments", "")
        if not name:
            continue
        if not isinstance(arguments, str):
            arguments = json.dumps(arguments, ensure_ascii=False)
        lines.append(f"- {name} {arguments}")
    if not lines:
        return text
    block = "[工具调用]\n" + "\n".join(lines)
    return f"{text}\n\n{block}" if text.strip() else block


def _with_reasoning(response: str, reasoning: str) -> str:
    """把思考摆到回答前面，一起进流水账。

    只在有话的时候加，不然每条流水都多两行空标题。**思考先截、回答后截**：
    如果以后把 `PAYLOAD_LIMIT` 调成正数，思考只占三分之一，避免它把回答挤掉 ——
    "它到底答了什么"才是首先要看到的。现在默认 0（不截），两段都全留。
    """
    if not reasoning:
        return response
    return f"[思考]\n{clip(reasoning, PAYLOAD_LIMIT // 3)}\n\n[回答]\n{response}"


class _Retryable(Exception):
    """内部标记：这类错误可以重试。"""
