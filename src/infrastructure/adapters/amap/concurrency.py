# src/infrastructure/adapters/amap/concurrency.py
"""MCP 服务的并发位 —— 同一个服务最多几个请求同时在飞。

**高德那边单个服务并发 3**（2026-10-26 你确认的）：超了那边会拒。我们的入口不止一个
（企微常驻进程、CLI 每条消息一个进程、后台的定时任务），所以要两把锁一起上：

1. **跨进程 + 跨实例**：**N 个锁文件 + `flock`**。谁抢到哪个文件谁发；进程崩了锁
   自动放（`flock` 跟着 fd 走，不会留下要人手动清的锁）。**这是真正起作用的那把** ——
   `flock` 是**按"打开的文件"**算的，同一个进程里另外 `open()` 一次再锁，也会被挡住
   （实测过：两条消息各自的栈各开各的 fd，第二个照样等）。
2. **同一实例内**：`threading.BoundedSemaphore` —— 一个 provider 被几个线程共用时
   （以后真把补详情做成并行）先在内存里挡住，省得每次都去开文件。
"""

from __future__ import annotations

import fcntl
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

# 一个 MCP 服务最多几个请求在飞（高德的限制）。写死在这里、不放进配置：
# 这是**对方的限制**，不是我们的偏好，改成别的数只会把请求打成失败。
DEFAULT_SLOTS = 3
# 等不到并发位时最多等多久（秒）。这段时间里别的请求一般几百毫秒就回来了；
# 等这么久还没有位，说明是别人卡住了 —— 如实报"没等到"，别无限期挂着。
DEFAULT_TIMEOUT = 30.0


class ServiceSlots:
    """一个服务的并发位。`slot()` 拿一个、用完自动放。"""

    def __init__(
        self,
        *,
        slots: int = DEFAULT_SLOTS,
        lock_dir: str | Path | None = None,
        name: str = "mcp",
        timeout: float = DEFAULT_TIMEOUT,
    ) -> None:
        self._count = max(1, int(slots))
        self._timeout = max(0.0, float(timeout))
        self._name = name
        self._thread_slots = threading.BoundedSemaphore(self._count)
        # **不给目录就只在进程内限制**（测试、单进程 CLI）：跨进程那半要落到盘上，
        # 由组合根决定放哪儿（跟库文件放一起）。
        self._dir = Path(lock_dir) if lock_dir is not None else None
        if self._dir is not None:
            self._dir.mkdir(parents=True, exist_ok=True)

    @property
    def count(self) -> int:
        return self._count

    @contextmanager
    def slot(self) -> Iterator[None]:
        """占一个并发位。等不到就抛 `TimeoutError`（调用方翻成自己的错误）。"""
        if not self._thread_slots.acquire(timeout=self._timeout):
            raise TimeoutError(f"进程里已经没有并发位了（{self._count} 个都在用）")
        handle = None
        try:
            if self._dir is not None:
                handle = self._lock_file()
            yield
        finally:
            if handle is not None:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
                finally:
                    handle.close()
            self._thread_slots.release()

    # ---- 跨进程那半 ----

    def _lock_file(self) -> object:
        assert self._dir is not None
        deadline = time.monotonic() + self._timeout
        while True:
            for index in range(self._count):
                handle = open(self._dir / f"{self._name}-{index}.lock", "a+")
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError:
                    handle.close()
                    continue
                return handle
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"别的进程占着这个服务的并发位（{self._count} 个都在用）"
                )
            time.sleep(0.05)


__all__ = ["DEFAULT_SLOTS", "DEFAULT_TIMEOUT", "ServiceSlots"]
