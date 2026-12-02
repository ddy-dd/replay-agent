# src/main.py
"""程序入口 —— 跑一轮日常任务就退出。定时交给系统。

    python -m src.main                    # 跑一轮
    python -m src.main --recent-days 30   # 参数见 stacks/daily.py

自己不在进程里守夜（不 sleep、不循环）：什么时候跑、跑多勤、机器睡了怎么办，
这些交给 launchd / crontab，它们本来就管这些，而且管得比我们好。
"""

from __future__ import annotations

from src.interfaces.stacks.daily import main

if __name__ == "__main__":
    raise SystemExit(main())
