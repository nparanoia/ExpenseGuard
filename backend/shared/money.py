"""元和分的转换。库内用分，接口用两位小数字符串。"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation


def parse_yuan(value: str) -> int:
    try:
        amount = Decimal(value)
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise ValueError("金额格式不正确") from exc
    if not amount.is_finite():
        raise ValueError("金额格式不正确")
    if amount != amount.quantize(Decimal("0.01")):
        raise ValueError("金额最多两位小数")
    fen = int((amount * 100).quantize(Decimal("1")))
    return fen


def format_yuan(fen: int) -> str:
    sign = "-" if fen < 0 else ""
    cents = abs(fen)
    return f"{sign}{cents // 100}.{cents % 100:02d}"
