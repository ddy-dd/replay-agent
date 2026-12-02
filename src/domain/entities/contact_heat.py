# src/domain/entities/contact_heat.py
"""热度 —— "这个人这段时间到底聊了多少"。

**为什么热度不能从本地库里算。**

本地库里的条数是**我们自己决定留的**（回填目标，冷的人几百、热的人几千），
它衡量的是"我们想留多少"，不是"他聊了多少"。实测 `小林` 一天能发 600 条，
本地留的那点连半天都盖不住。拿库里的量当热度会得出"这人挺冷的"这种完全反过来的结论。

所以热度只有一个可信来源：**按日期窗口直接去问 wechat-cli**。它不进消息表，
是"探测"出来的。而"该往本地留多少"反过来由热度决定（`domain.services.sync_depth`）
—— 两条路各走一边，互相当依据就会自己给自己发卷子。

**"没记录"和"没聊"必须一样对待。** 用户明确说过：`小林` 5 月、8 月两个整月的空白
是**这台机器上没有记录**，不是那两个月没说话。但机器分辨不了这两件事，所以规则里
一律按"该窗口不达标"处理 —— 宁可让"半年档"晚一点生效，也不能把"我硬盘里没存"
当成"我们聊了半年"。

（单位：中文粗估 1.5 字 ≈ 1 token。集中在 CHARS_PER_TOKEN，将来要调只改一处。）
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta

CHARS_PER_TOKEN = 1.5
WEEK = "week"
MONTH = "month"


def tokens_from_chars(chars: int) -> int:
    return int(chars / CHARS_PER_TOKEN)


###DailyHeat可以改成7天Heat，在每周向agent推送新聊天记录的时候顺便计算，完全没必要每天拉一次
@dataclass(frozen=True)
class DailyHeat:
    """探测回来的最小单位：某一天聊了多少。"""

    day: date
    messages: int = 0
    chars: int = 0

    @property
    def tokens(self) -> int:
        return tokens_from_chars(self.chars)

#####每周有每周的标准，即便一周完成了一个月的标准，但是没完成其他三周的标准依然不算热聊
@dataclass(frozen=True)
class HeatWindow:
    """一个统计窗口（一周 / 一月）里的量。

    `complete` 是必须的，而且两个方向上的用法是**不对称**的：

    - 判断"够热"时，没过完的窗口**算数** —— 它只会越涨越高，现在已经过线就是过线；
    - 判断"够冷"时，没过完的窗口**一律不算** —— 今天才周一，"这周很冷"是废话，
      拿它去触发缩索引会把索引来回删。

    这个不对称就是"防止阈值边界来回抖"的第一道闸。
    """

    start: date
    end: date
    messages: int = 0
    chars: int = 0
    complete: bool = True

    @property
    def tokens(self) -> int:
        return tokens_from_chars(self.chars)

    @property
    def has_records(self) -> bool:
        return self.messages > 0

    def label(self) -> str:
        return f"{self.start:%Y-%m-%d}"


@dataclass(frozen=True)
class HeatSeries:
    """一串**时间正序、首尾相接、没有缺口**的窗口。

    缺口一律用空窗口补上：既然后面要判断"连续 N 周达标"，就不能让缺失的窗口
    在序列里凭空消失 —— 那样 4 月和 7 月会"接"在一起，看起来像连续热了两周。
    """

    session_id: str
    kind: str
    windows: tuple[HeatWindow, ...] = ()

    def last(self, n: int) -> tuple[HeatWindow, ...]:
        return self.windows[-n:] if n > 0 else ()

    def completed(self) -> tuple[HeatWindow, ...]:
        """**已经过完**的窗口。当前这一周/这一个月还没过完，不能拿来判冷。"""
        return tuple(w for w in self.windows if w.complete)

    def all_hot(self, n: int, threshold: int) -> bool:
        """最近 n 个**过完了的**窗口是否都 ≥ threshold。

        **2026-11-02 修**：以前这里用的是 `last(n)`，把"包含今天"的那一格也算进去。
        而 weekly 是**周一 04:00** 跑的 —— 那一格才过了四个钟头，几乎必然是 0 tok，
        于是"连热四周"永远判不出来：`ADMIT`（OUT → IN）从上线到现在**一次都没发生过**，
        `PERMANENT` 同理（月初跑不起来）。这就是"每周跑完没人动"的根因。

        和 `all_cold` 一个口径：当前这一周还没过完，**不能拿它定论**。它已经够热也
        不算数 —— 多等一周，比永远进不来强。
        """
        if n <= 0:
            return False                      # 空集合的逻辑真值不能漏出去
        window = self.completed()[-n:]
        if len(window) < n:
            return False                      # 记录还不够长，谈不上"连续 n 个"
        return all(w.tokens >= threshold for w in window)

    def all_cold(self, n: int, threshold: int) -> bool:
        """最近 n 个**过完了的**窗口是否都 < threshold。

        **没过完的窗口一律不算冷**（周一上午这一周当然是 0，那不是"冷"，是"还没到"），
        所以这里是往回收 n 个**完整**窗口，而不是 `last(n)`。

        2026-11-01 改：原来写的是 `all(w.complete and ... for w in last(n))`，
        而序列最后一格永远是"包含今天"的那个窗口、它的 `complete` 恒为 False
        （`build_series` 里 `complete = until > end`）—— 于是 `all_cold` 在真实数据上
        **永远为 False**，`SHRINK` 这条分支从来没执行过。测试没抓到是因为用例层
        用手搓的 `complete=True` 窗口调 `decide`，只有 `build_series` 造出来的是
        带一个未完成尾巴的。
        """
        if n <= 0:
            return False
        window = self.completed()[-n:]
        if len(window) < n:
            return False
        return all(w.tokens < threshold for w in window)

    def total_tokens(self) -> int:
        return sum(w.tokens for w in self.windows)

    def find(self, start: date) -> HeatWindow | None:
        for window in self.windows:
            if window.start == start:
                return window
        return None

    def sparkline(self, width: int = 40, cap: int | None = None) -> str:
        """一行看趋势。空窗口画成 `·`，用来一眼看出"缺口"和"真冷"的区别。

        `width<=0` 画**空**（跟 `last(0)` 一个意思），不是"画全部" —— 想要全部就别传。
        `cap` 是固定的量程；**不传或传了非正数**才按数据自动定量程（"没有量程"和
        "量程是 0" 是一回事，0 没法当量程用）。
        """
        if width <= 0:
            return ""
        blocks = " ▁▂▃▄▅▆▇█"
        top = cap if cap and cap > 0 else (max((w.tokens for w in self.windows), default=0) or 1)
        out = []
        for window in self.windows[-width:]:
            if not window.has_records:
                out.append("·")
                continue
            level = min(8, max(1, round(window.tokens / top * 8)))
            out.append(blocks[level])
        return "".join(out)


# ---------------------------------------------------------------- 组装

def _week_start(day: date) -> date:
    return day - timedelta(days=day.weekday())


def _month_start(day: date) -> date:
    return day.replace(day=1)


def _shift_month(day: date, delta: int) -> date:
    index = day.year * 12 + (day.month - 1) + delta
    return date(index // 12, index % 12 + 1, 1)


def _period_starts(kind: str, until: date, periods: int) -> list[date]:
    """最近 periods 个窗口的起点，时间正序，最后一个是包含 until 的那个窗口。"""
    if kind == WEEK:
        last = _week_start(until)
        return [last - timedelta(weeks=periods - 1 - i) for i in range(periods)]
    last = _month_start(until)
    return [_shift_month(last, i - (periods - 1)) for i in range(periods)]


def _period_end(kind: str, start: date) -> date:
    if kind == WEEK:
        return start + timedelta(days=6)
    return _shift_month(start, 1) - timedelta(days=1)


def build_series(
    daily: Sequence[DailyHeat] | Iterable[DailyHeat],
    *,
    session_id: str,
    kind: str = WEEK,
    until: date,
    periods: int,
) -> HeatSeries:
    """把逐日探测结果聚成连续窗口序列。

    窗口范围**只由 `until` 和 `periods` 决定**，不由数据决定 —— 数据里没有的日子
    照样生成空窗口。这是"缺口不能糊过去"那条规矩的落地点。
    """
    buckets: dict[date, list[int]] = {}
    for sample in daily:
        start = _week_start(sample.day) if kind == WEEK else _month_start(sample.day)
        cell = buckets.setdefault(start, [0, 0])
        cell[0] += sample.messages
        cell[1] += sample.chars

    windows: list[HeatWindow] = []
    for start in _period_starts(kind, until, periods):
        end = _period_end(kind, start)
        counts = buckets.get(start, [0, 0])
        windows.append(
            HeatWindow(
                start=start,
                end=end,
                messages=counts[0],
                chars=counts[1],
                complete=until > end,       # 今天还没过完的那个窗口，不算完整
            )
        )
    return HeatSeries(session_id=session_id, kind=kind, windows=tuple(windows))
