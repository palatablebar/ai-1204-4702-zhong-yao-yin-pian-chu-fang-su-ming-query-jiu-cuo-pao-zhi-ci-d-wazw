"""版号语义排序与比较基础设施。

版号形如 ``CP-2020-R1`` / ``CP-2025-R2`` / ``CP-2025-R10``，其中数字段
（年份、R 后的序列号）必须按数值比较。直接使用字符串字典序会得到
``"CP-2025-R10" < "CP-2025-R2"`` 的错误结论（TRAP：文本比较让 R10 早于 R2），
进而导致分版本禁用别名继承、重叠窗口裁决取错最新版本、回放归因错位。

本模块只依赖标准库，属于架构 DAG 的 ``core`` 基础设施层，可被任意业务模块导入。
"""

from __future__ import annotations

import re
from typing import Sequence

_TOKEN_SPLIT_RE = re.compile(r"(\d+)")


def revision_sort_key(revision_id: str | None) -> tuple[tuple[int, object], ...]:
    """把版号拆成 ``(类型标记, 值)`` 的确定性排序键。

    数字段标记为 ``(1, int)`` 按数值比较；非数字文本段标记为
    ``(0, str.casefold())`` 按忽略大小写的文本比较。类型标记保证不同结构的
    段在任何 Python 版本下都不会触发 ``int < str`` 的 TypeError。

    示例::

        CP-2025-R2  -> ((0, 'cp-'), (1, 2025), (0, '-r'), (1, 2))
        CP-2025-R10 -> ((0, 'cp-'), (1, 2025), (0, '-r'), (1, 10))
    """
    text = str(revision_id or "").strip()
    key: list[tuple[int, object]] = []
    for token in _TOKEN_SPLIT_RE.split(text):
        if token == "":
            continue
        if token.isdigit():
            key.append((1, int(token)))
        else:
            key.append((0, token.casefold()))
    return tuple(key)


def compare_revision_ids(left: str | None, right: str | None) -> int:
    """语义比较两个版号，返回 ``-1``（left 更早）/ ``0``（相等）/ ``1``（left 更新）。"""
    left_key = revision_sort_key(left)
    right_key = revision_sort_key(right)
    if left_key == right_key:
        return 0
    return 1 if left_key > right_key else -1


def revision_ids_equal(left: str | None, right: str | None) -> bool:
    return compare_revision_ids(left, right) == 0


def is_revision_at_least(candidate: str | None, base: str | None) -> bool:
    """``candidate`` 的语义版号是否不早于 ``base``（>=）。"""
    return compare_revision_ids(candidate, base) >= 0


def is_revision_newer(candidate: str | None, base: str | None) -> bool:
    """``candidate`` 的语义版号是否严格晚于 ``base``（>）。"""
    return compare_revision_ids(candidate, base) > 0


def sort_revision_ids(revision_ids: Sequence[str], reverse: bool = False) -> list[str]:
    """按语义版号排序（默认从旧到新），结果确定且与输入顺序无关。"""
    return sorted(revision_ids, key=revision_sort_key, reverse=reverse)


def select_latest_revision(revision_ids: Sequence[str]) -> str | None:
    """返回语义版号最新的一个；空序列返回 ``None``。"""
    if not revision_ids:
        return None
    return max(revision_ids, key=revision_sort_key)


def introduced_revision_applies(
    introduced_in_revision: str | None,
    active_revision_id: str | None,
) -> bool:
    """分版本规则/禁用别名的继承生效判定。

    - ``introduced_in_revision`` 为空或 ``ALL``：跨版本永久生效；
    - 两个版号完全相同：当版生效；
    - 否则按语义版号判断：引入版本不晚于当前激活版本即持续继承
      （如 ``CP-2020-R1`` 引入的禁令在 ``CP-2025-R2`` / ``CP-2025-R10`` 均有效；
      而 ``CP-2025-R10`` 才引入的禁令在 ``CP-2025-R2`` 下不生效）。
    """
    introduced = (introduced_in_revision or "").strip()
    active = (active_revision_id or "").strip()
    if not introduced or introduced.upper() == "ALL":
        return True
    if not active:
        # 没有激活版本上下文时，保守视为全局规则已生效（与历史行为一致）。
        return True
    if introduced == active:
        return True
    return compare_revision_ids(introduced, active) <= 0
