# src/infrastructure/persistence/rag_registry_impl.py
"""RAG 登记处的落盘实现 —— 一个小 JSON 文件。

只记一件会变的事：**每个人的索引现在在哪一档**（见 `application/ports/rag_registry`）。
它在每次判定时都在动，所以必须落盘 —— "该缩"和"已经缩过"是两回事。

`launched_on` 留着：它是这个文件的生辰（第一版记"老/新"时写下的），
排错时要能说出"这套判定是从哪天开始记的"。不再读它做任何判断。

文件里原来还有一份 `tenure`（老/新）—— 那个概念已经去掉了（门槛对所有人一样），
读的时候顺手丢掉：留着它会让人以为登记处还在分老新。
"""

from __future__ import annotations

import fcntl
import json
import os
import sys
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from src.domain.services.rag_lifecycle import RagState


@dataclass
class JsonRagRegistry:
    path: Path
    _data: dict = field(default_factory=dict, repr=False)
    # 这个进程改过哪几个人。落盘时只把这几个人盖到磁盘上，别把整份内存状态
    # 倒出去 —— 两个进程各改一个人，后写的会把先写的改动整份抹掉。
    _dirty: set[str] = field(default_factory=set, repr=False)
    # 这次读盘是不是读坏了。读坏了会按空状态继续（每周判定不能因此停），
    # 但**灌索引不能拿它当"谁都没达标"**：那会把所有人的分区一次清光。
    _corrupt: bool = field(default=False, repr=False)
    # 上一次纯解析失败的原因（只给告警文案用，不参与判断）
    _last_error: str = field(default="", repr=False)

    def __post_init__(self) -> None:
        self.path = Path(self.path)
        self._data = self._load()

    # ---- 落盘 ----

    def _load(self) -> dict:
        return self._read()

    def _parse_file(self) -> dict | None:
        """**纯解析：只读不改。** 读不出来（或文件不在）返回 None。

        `save()` 里"写前重读"必须用它。不能用 `_read()`：那个读坏时会把文件改名
        并返回**空 state**，拿那份空 state 去合并，等于把别人的状态全抹成 OUT
        —— 2026-11-01 复现过：磁盘被外部改坏后只要再改一个人，登记处就只剩那一个人。
        """
        if not self.path.exists():
            return None
        try:
            with open(self.path, encoding="utf-8") as handle:
                data = json.load(handle)
            if not isinstance(data, dict):
                raise ValueError("顶层不是对象")
            if not isinstance(data.get("state", {}), dict):
                raise ValueError("state 不是对象")
        except (OSError, json.JSONDecodeError, ValueError) as error:
            self._last_error = f"{type(error).__name__}：{error}"
            return None
        data.setdefault("launched_on", date.today().isoformat())
        data.setdefault("state", {})
        data.pop("tenure", None)        # 见模块开头：老/新这个概念没了
        return data

    def _read(self) -> dict:
        """启动时读盘。文件不在 → 空状态；坏了 → 备份那一份、告警、按空状态继续。

        坏文件**不能悄悄当空状态**：那等于把所有人的索引状态重置成 OUT，
        下次判定会重灌一遍（花钱、花时间），而日志里一个字都没有。
        备份留着重在"到底哪一步写坏的"能查。
        """
        data = self._parse_file()
        if data is not None:
            return data
        if not self.path.exists():
            return {"launched_on": date.today().isoformat(), "state": {}}
        # 走到这里 = 文件在、但读不出来
        self._corrupt = True
        backup = self.path.with_name(
            f"{self.path.name}.corrupt-{time.strftime('%Y%m%d-%H%M%S')}"
        )
        try:
            self.path.replace(backup)
            saved = f"已备份到 {backup.name}"
        except OSError as rename_error:
            saved = f"备份也失败了（{rename_error}）"
        sys.stderr.write(
            f"[登记处] {self.path} 读不出来（{self._last_error}）；{saved}。"
            f"状态先全部按 OUT 算，下次判定会重建索引。\n"
        )
        return {"launched_on": date.today().isoformat(), "state": {}}

    @contextmanager
    def _locked(self):
        """跨进程的一把锁（`.lock` 放同目录）。读-改-写整段都要在锁里。"""
        lock_path = self.path.with_suffix(self.path.suffix + ".lock")
        with open(lock_path, "w", encoding="utf-8") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._locked():
            # 锁里重新读一遍：别的进程可能刚改过别人。只覆盖自己动过的键。
            #
            # **必须用纯解析**（2026-11-01）：`_read()` 读坏时会把文件改名并返回空
            # state，拿那份空 state 当底稿，合并完只剩 dirty 的那几个键 —— 其余人的
            # 状态全被写成 OUT。实测：{a:in,b:in,c:permanent} → 文件被外部改坏 →
            # 改一个人 → 磁盘只剩 {d:in}。读不出来就退回**本进程内存里的全量状态**。
            disk = self._parse_file()
            base = disk if disk is not None else self._data
            state = dict(base.get("state") or {})
            for key in self._dirty:
                state[key] = self._data["state"][key]
            merged = {
                "launched_on": (
                    (disk or {}).get("launched_on")
                    or base.get("launched_on")
                    or self._data.get("launched_on")
                    or date.today().isoformat()
                ),
                "state": state,
            }
            # 临时文件名**每次都不一样**：两个写入方共用同一个 `.tmp` 时，
            # 一个刚写完、另一个把它删掉替换，前一个的 `replace` 就会
            # FileNotFoundError（或者把别人写的内容替换成自己的半份）。
            fd, tmp_name = tempfile.mkstemp(
                dir=self.path.parent, prefix=self.path.name + ".", suffix=".tmp"
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    json.dump(merged, handle, ensure_ascii=False, indent=2, sort_keys=True)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.replace(tmp_name, self.path)   # 原子替换：断电也不会留下半个文件
            except BaseException:
                try:
                    os.unlink(tmp_name)
                except OSError:
                    pass
                raise
            self._data = merged
            self._dirty.clear()

    # ---- 端口实现 ----

    @property
    def corrupt(self) -> bool:
        """这次读盘读坏了没有。灌索引那边看到 True 要**不清分区**（见 sessions_in_rag）。"""
        return self._corrupt

    def state_of(self, session_id: str) -> RagState:
        stored = self._data["state"].get(session_id)
        if not stored:
            return RagState.OUT
        try:
            return RagState(stored)
        except ValueError:
            # 旧版本写的词 / 手改出来的坏值：按"没进 RAG"算。
            # **不许抛** —— 抛出去会让 daily 灌索引每天失败（而坏值一直在），
            # 也会让每周判定整轮记成"没算成"，直到有人手工改文件。
            sys.stderr.write(
                f"[登记处] {session_id} 的状态是 {stored!r}，认不出来，按 OUT 算\n"
            )
            return RagState.OUT

    def set_state(self, session_id: str, state: RagState) -> None:
        self._data["state"][session_id] = state.value
        self._dirty.add(session_id)
        self.save()

    def forget(self, session_id: str) -> None:
        self._data["state"][session_id] = RagState.OUT.value
        self._dirty.add(session_id)
        self.save()


__all__ = ["JsonRagRegistry"]
