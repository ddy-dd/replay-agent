// OpenClaw 微信直连：单聊进来一句话，交给本仓库的回复链，把最终文字送回微信。
//
// 用 `reply_dispatch` 而不是 OpenClaw 内置的 agent：这句话本来就是要走
// `Dispatcher` 的，让 OpenClaw 的模型再包一层只会多花一次钱。钩子 return
// `handled` 之后，OpenClaw 就不再调自己的模型。
//
// **等待期间可以先说几句**：`reply_dispatch` 给了一个 host dispatcher，
// `sendBlockReply()` 能往同一个会话里补消息。桥的 `[进度] …`（stderr）就靠它
// 变成微信里的一条条短句（"找到 6 条旧事""查了一下记录，找到 2 条"）；
// 桥自己的日志仍然只进 OpenClaw 日志，不冒充聊天内容。
//
// **仓库路径必须显式配**：OpenClaw 运行时会把本地插件拷进
// `~/.openclaw/tmp/plugin-captures/...`，`import.meta.url` 指向的是那份拷贝，
// 不是本仓库；从拷贝往上两级找 `.venv` 会 ENOENT。所以读
// `plugins.entries.reply-agent-wechat-bridge.config.repoRoot`；没配就在微信里
// 回一句怎么配，不猜。
//
// **消息用 stdin 递**：JSON 里可能带引号、换行、emoji，走 argv 虽然不经 shell，
// 但长度和转义没必要在这里再赌一次。桥那边也接受 argv / stdin 两种。

import { spawn } from "node:child_process";
import path from "node:path";

import { definePluginEntry } from "openclaw/plugin-sdk/plugin-entry";

const BRIDGE_MODULE = "src.interfaces.cli.wechat_bridge";
const HOOK_TIMEOUT_MS = 2 * 15 * 60 * 1000;
const MAX_OUTPUT_CHARS = 4 * 1024 * 1024;
const PROGRESS_PREFIX = "[进度] ";

/** 桥的 stderr 里只有这一种行是给用户看的；告警和 traceback 只进日志。 */
function parseProgress(line) {
  const text = line.trim();
  return text.startsWith(PROGRESS_PREFIX)
    ? text.slice(PROGRESS_PREFIX.length).trim()
    : "";
}

/** 起一个桥进程，把 JSON 从 stdin 递进去，收最终文字。 */
function runBridge(python, repoRoot, payload, onProgress) {
  return new Promise((resolve, reject) => {
    const child = spawn(python, ["-m", BRIDGE_MODULE], {
      cwd: repoRoot,
      env: { ...process.env, PYTHONPATH: repoRoot },
    });
    let stdout = "";
    let stderr = "";
    let stderrPartial = "";
    let settled = false;
    let timer = null;

    const finish = (error, value) => {
      if (settled) return;
      settled = true;
      if (timer) clearTimeout(timer);
      if (error) {
        error.stderr = stderr;
        reject(error);
      } else {
        resolve(value);
      }
    };

    timer = setTimeout(() => {
      child.kill("SIGKILL");
      finish(new Error(`bridge timed out after ${HOOK_TIMEOUT_MS} ms`));
    }, HOOK_TIMEOUT_MS);

    const collect = (chunk, which) => {
      if (which === "stdout") stdout += chunk;
      else stderr += chunk;
      if (stdout.length + stderr.length > MAX_OUTPUT_CHARS) {
        child.kill("SIGKILL");
        finish(new Error("bridge output too large"));
      }
    };

    // 一行一行看 stderr：`[进度] …` 交给 onProgress（发进微信），其余照旧进日志。
    const handleStderrLine = (line) => {
      const trimmed = line.trim();
      if (!trimmed) return;
      console.error(`[reply-agent] ${trimmed}`);
      const progress = parseProgress(trimmed);
      if (progress && onProgress) {
        try {
          onProgress(progress);
        } catch (error) {
          // 进度发不出去不能带走最终答案
          console.error(`[reply-agent] progress delivery failed: ${String(error)}`);
        }
      }
    };

    child.stdout.setEncoding("utf8");
    child.stderr.setEncoding("utf8");
    child.stdout.on("data", (chunk) => collect(chunk, "stdout"));
    child.stderr.on("data", (chunk) => {
      collect(chunk, "stderr");
      stderrPartial += chunk;
      const lines = stderrPartial.split("\n");
      stderrPartial = lines.pop() ?? "";
      for (const line of lines) handleStderrLine(line);
    });
    child.on("error", (error) => finish(error));
    child.on("close", (code, signal) => {
      if (stderrPartial.trim()) {
        handleStderrLine(stderrPartial);
        stderrPartial = "";
      }
      if (code === 0) finish(null, stdout);
      else finish(new Error(`bridge exited ${code ?? signal}`));
    });
    child.stdin.on("error", (error) => finish(error));
    child.stdin.end(payload, "utf8");
  });
}

export default definePluginEntry({
  id: "reply-agent-wechat-bridge",
  name: "Reply Agent WeChat Bridge",
  description: "Forward Weixin direct messages to the local reply-agent.",
  register(api) {
    const repoRoot = String(
      api.pluginConfig?.repoRoot ?? process.env.REPLY_AGENT_ROOT ?? "",
    ).trim();
    const python = repoRoot ? path.join(repoRoot, ".venv", "bin", "python") : "";

    if (repoRoot) {
      // stderr：`openclaw plugins inspect --json` 的 stdout 不能被这行污染
      console.error(`[reply-agent] repo root: ${repoRoot}`);
    } else {
      console.error(
        "[reply-agent] repoRoot is not configured; set " +
          "plugins.entries.reply-agent-wechat-bridge.config.repoRoot",
      );
    }

    api.on(
      "reply_dispatch",
      async (event, ctx) => {
        const inbound = event.ctx ?? {};
        // 只接微信单聊；别的通道和群聊照旧交给 OpenClaw 自己的流程。
        const surface = String(inbound.Provider ?? inbound.Surface ?? "");
        if (surface !== "openclaw-weixin") return;
        if (inbound.ChatType && inbound.ChatType !== "direct") return;
        if (event.isTailDispatch) return;

        // CommandBody 是 finalize 之后的干净正文；空串不能挡住 Body 里的真话
        const text =
          [inbound.CommandBody, inbound.Body, inbound.BodyForCommands]
            .map((value) => String(value ?? "").trim())
            .find(Boolean) ?? "";

        // 这一轮由我们接管：最终文字和进度都通过 host dispatcher 发。
        let blocks = 0;
        const finish = async (finalText, outcome, detail = "") => {
          const queuedFinal = Boolean(
            finalText && ctx.dispatcher.sendFinalReply({ text: finalText }),
          );
          // 等这一轮的消息真发完再交差，免得 gateway 收尾时把还没送出的气泡丢掉。
          try {
            await ctx.dispatcher.waitForIdle();
          } catch (error) {
            console.error(`[reply-agent] dispatcher settle failed: ${String(error)}`);
          }
          if (outcome === "error") {
            ctx.recordProcessed("error", detail ? { error: detail } : undefined);
            ctx.markIdle("message_error");
          } else {
            ctx.recordProcessed("completed");
            ctx.markIdle("message_completed");
          }
          // 宿主自己的接管路径也是读 getQueuedCounts()；拿不到就按我们发出的条数报。
          let counts = { tool: 0, block: blocks, final: queuedFinal ? 1 : 0 };
          try {
            const live = ctx.dispatcher.getQueuedCounts?.();
            if (live && typeof live.block === "number") {
              counts = {
                tool: live.tool ?? 0,
                block: live.block,
                final: live.final ?? counts.final,
              };
            }
          } catch (error) {
            console.error(`[reply-agent] queued counts unavailable: ${String(error)}`);
          }
          return { handled: true, queuedFinal, counts };
        };

        if (!text) return finish("这一版只认文字消息。", "completed");
        if (!repoRoot) {
          return finish(
            "[!] 回复助手没配仓库路径：plugins.entries.reply-agent-wechat-bridge.config.repoRoot",
            "error",
            "repoRoot is not configured",
          );
        }

        const messageId = String(inbound.MessageSid ?? "");
        const senderId = String(inbound.SenderId ?? inbound.From ?? "");
        const senderName = String(inbound.SenderName ?? "");
        const chatId = String(
          event.sessionKey ?? inbound.SessionKey ?? inbound.To ?? "",
        );
        const payload = JSON.stringify({
          channel: "openclaw",
          chat_id: chatId,
          sender_id: senderId,
          sender_name: senderName,
          message_id: messageId,
          text,
          is_group: false,
        });

        console.log(
          `[reply-agent] inbound ${text.length} chars from ${senderId || "?"}` +
            (messageId ? ` (message ${messageId})` : ""),
        );

        // 用户等回复的时候先说两句：把桥的 `[进度] …` 当成 block 回复发出去。
        const onProgress = (progressText) => {
          if (!progressText) return;
          if (ctx.dispatcher.sendBlockReply({ text: progressText })) blocks += 1;
        };

        try {
          // 触发"对方正在输入"之类的回复前状态；失败不影响正文
          Promise.resolve(ctx.onReplyStart?.()).catch(() => {});
          const stdout = await runBridge(python, repoRoot, payload, onProgress);
          const answer = stdout.trim();
          console.log(`[reply-agent] outbound ${answer.length} chars`);
          return finish(answer || "（回复助手这次没给出内容）", "completed");
        } catch (err) {
          // 桥自己的 traceback 在 stderr；只把最后三行带回微信，太长会刷屏。
          const detail = String(err?.stderr || err?.message || err).trim();
          console.error(`[reply-agent] bridge failed: ${detail}`);
          return finish(
            `[!] 回复助手出错：${detail.split("\n").slice(-3).join(" / ")}`,
            "error",
            detail,
          );
        }
      },
      { timeoutMs: HOOK_TIMEOUT_MS },
    );
  },
});
