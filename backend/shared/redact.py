"""展示和送入模型/可观测前去掉身份证号、银行卡号。"""

from __future__ import annotations

import re

_ID_CARD = re.compile(r"(?<!\d)\d{17}[\dXx](?!\d)")
_BANK_CARD = re.compile(r"(?<!\d)\d{16,19}(?!\d)")


def redact_text(text: str) -> str:
    text = _ID_CARD.sub("[身份证已隐去]", text)
    return _BANK_CARD.sub("[卡号已隐去]", text)


def redact_obj(value: object) -> object:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact_obj(item) for item in value]
    if isinstance(value, tuple):
        return [redact_obj(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_obj(item) for key, item in value.items()}
    return value
