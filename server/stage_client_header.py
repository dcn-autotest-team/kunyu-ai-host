"""#428：舞台角色的非浏览器客户端必须显式声明来源。

浏览器舞台页握手一定带 ``Origin``；完全不带的只可能是脚本/运维客户端。
它们须用 ``X-Kunyu-Stage: 1`` 表明身份，否则 4403 拒绝——避免任何拿到
控制面凭据的人绕过来源校验静默驱动舞台。

纯 stdlib：判据进 GitHub 静态门（tests/test_stage_client_header_static.py）。
"""
from __future__ import annotations

from typing import Sequence

HEADER = "X-Kunyu-Stage"
VALUE = "1"


def declared(values: Sequence[str]) -> bool:
    """``Headers.getall`` 的结果：恰好一条、值恰为 ``1`` 才采信。

    重复头（两条 ``1``）、逗号拼接（``1,1``）、空串、``0`` 与任意更长的值
    都不算声明——中继或中间层可能改写、拼接同名头，宽松匹配等于放行伪造。
    """
    return len(values) == 1 and values[0].strip() == VALUE
