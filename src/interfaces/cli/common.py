# src/interfaces/cli/common.py
"""几条命令行共用的小零件 —— **只放真的逐字重复过的**，不为共用而共用。

现在只有一件：`need_llm`。四个 CLI（profile / reply / travel / reply_eval）原来各写
一份一模一样的八行（"没配 key 就打印提示、退 2"），改一处的提示方式另一处不会跟着变。
"""

from __future__ import annotations

import sys

from src.infrastructure.config import AppConfig, missing_key_hint


def need_llm(config: AppConfig) -> bool:
    """配了模型 key 就返回 True；没配就打印那句提示（stderr）并返回 False。

    调用方约定：False 时退 **2**（跟企业微信 / 行程那两个入口一个规矩 ——
    "没配 key"和"这一下没跑成"是两回事）。
    """
    if config.llm_ready:
        return True
    print(missing_key_hint(), file=sys.stderr)
    return False


__all__ = ["need_llm"]
