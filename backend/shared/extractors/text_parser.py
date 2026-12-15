"""中文电子发票、出行行程单与车票的通用版式文本抽取规则。"""

from __future__ import annotations

import re
from datetime import date
from typing import TypedDict

from backend.shared.money import format_yuan, parse_yuan


class ExtractedTextFields(TypedDict):
    invoice_number: str
    invoice_code: str
    amount: str
    issue_date: str
    ride_date: str
    seller: str
    seller_tax_id: str
    buyer: str
    item_name: str
    item_names: tuple[str, ...]
    travel_route: str
    is_refund_fee: bool
    is_red_invoice: bool
    confidence: str


_RED_INVOICE_RE = re.compile(r"红\s*字\s*(?:电\s*子\s*)?发\s*票|销\s*项\s*负\s*数|冲\s*红")
_REFUND_FEE_RE = re.compile(r"退\s*票\s*费|改\s*签\s*费|退改手续费|(?<![\u4e00-\u9fa5])退\s*票(?![\u4e00-\u9fa5])")

_TOTAL_PRI1_PATTERNS = (
    re.compile(
        r"(?:价\s*税\s*合\s*计|[（(]\s*小\s*写\s*[）)])[^\n0-9\-¥￥]{0,28}"
        r"(?:[¥￥]\s*)?(-?[0-9]{1,3}(?:,[0-9]{3})*\.[0-9]{1,2}|-?[0-9]+\.[0-9]{1,2})\s*[¥￥]?"
    ),
)
_TOTAL_PRI2_PATTERNS = (
    re.compile(
        r"(?:合\s*计\s*金\s*额|实\s*付\s*金\s*额|总\s*金\s*额|订\s*单\s*金\s*额|退\s*票\s*费|票\s*价|车\s*费)"
        r"[^\n0-9\-¥￥]{0,16}(?:[¥￥]\s*)?(-?[0-9]{1,3}(?:,[0-9]{3})*\.[0-9]{1,2}|-?[0-9]+\.[0-9]{1,2})\s*[¥￥元]?"
    ),
)
_SUM_LINE_KEYWORD = re.compile(r"合\s*计|总\s*计|共\s*计")
_DECIMAL_AMOUNT_RE = re.compile(r"(-?[0-9]{1,3}(?:,[0-9]{3})*\.[0-9]{1,2}|-?[0-9]+\.[0-9]{1,2})")
_YEN_ANY_PATTERN = re.compile(
    r"(?:[¥￥]|CNY\s*)(-?[0-9]{1,3}(?:,[0-9]{3})*\.[0-9]{1,2}|-?[0-9]+\.[0-9]{1,2}|-?[1-9][0-9]{0,5}(?=\s*[元\n]|$))"
    r"|(-?[0-9]{1,3}(?:,[0-9]{3})*\.[0-9]{1,2}|-?[0-9]+\.[0-9]{1,2})\s*[¥￥]"
)
_YUAN_RECEIPT_PATTERN = re.compile(r"([0-9]{1,3}(?:,[0-9]{3})*\.[0-9]{1,2}|[0-9]+\.[0-9]{1,2})\s*元")
_NON_TOTAL_RECEIPT_PREFIX = re.compile(r"单\s*价|余\s*额|原\s*额|税\s*额|指导价")
_NON_TOTAL_INT_EXCLUDE = re.compile(r"单\s*价|余\s*额|原\s*额|税\s*额|指导价|满\s*\d|减\s*\d|限|优惠|每|起|万|千|百|页|条|次")
_STANDALONE_DECIMAL_RE = re.compile(r"^\s*([1-9][0-9]{0,3}\.[0-9]{1,2})\s*$")
_STANDALONE_INT_LINE_RE = re.compile(r"^\s*([1-9][0-9]{0,2})\s*$")
_LABELED_INT_AMOUNT_RE = re.compile(
    r"(?:金\s*额|票\s*价|车\s*费|实\s*收|收\s*费)[：:\s]*([1-9][0-9]{0,4}(?:\.[0-9]{1,2})?)(?![0-9.])"
)
_STANDALONE_INT_YUAN_RE = re.compile(r"(?<![0-9.])([1-9][0-9]{0,4})\s*元")
_CN_UPPER_AMOUNT_RE = re.compile(
    r"([零〇壹贰貳叁參肆伍陆陸柒捌玖拾佰仟万萬]{1,12}[圆元]"
    r"(?:[零〇壹贰貳叁參肆伍陆陸柒捌玖]角)?(?:[零〇壹贰貳叁參肆伍陆陸柒捌玖]分)?[整正]?)"
)

_CN_DIGITS = {
    "零": 0,
    "〇": 0,
    "壹": 1,
    "贰": 2,
    "貳": 2,
    "叁": 3,
    "參": 3,
    "肆": 4,
    "伍": 5,
    "陆": 6,
    "陸": 6,
    "柒": 7,
    "捌": 8,
    "玖": 9,
}
_CN_UNITS = {"拾": 10, "佰": 100, "仟": 1000}

_NUMBER_PATTERNS = (
    re.compile(r"(?:发\s*票\s*号\s*码|电子发票号|发\s*票\s*号|票\s*号)[：:\s]*([0-9]{8,20})"),
    re.compile(r"(?:号\s*码|No\.?)[：:\s]*([0-9]{20})"),
)
_DIGITAL_20_FALLBACK = re.compile(r"(?<![0-9])(2[3-9][0-9]{18})(?![0-9])")
_PAPER_8_FALLBACK_LINE = re.compile(r"^\s*([0-9]{8})\s*$", re.MULTILINE)
_PAPER_8_FALLBACK_ANY = re.compile(r"(?<![0-9])([0-9]{8})(?![0-9])")
_YYYYMMDD_DATE_RE = re.compile(r"^20[1-3][0-9](?:0[1-9]|1[0-2])(?:0[1-9]|[12][0-9]|3[01])$")
_CODE_PATTERN = re.compile(r"(?:发\s*票\s*代\s*码|代\s*码)[：:\s]*([0-9]{10,12})")
_PAPER_CODE_12_FALLBACK = re.compile(r"(?<![0-9])([01][1-6][0-9]{10})(?![0-9])")
_LABELED_ISSUE_DATE_PATTERN = re.compile(
    r"(?:开\s*票\s*日\s*期)[：:\s]*"
    r"(20[1-3][0-9])\s*[-/年.]\s*(1[0-2]|0?[1-9])\s*[-/月.]\s*(3[01]|[12][0-9]|0?[1-9])"
)
_LABELED_RIDE_DATE_PATTERNS = (
    re.compile(
        r"(?:乘\s*车\s*日\s*期|出\s*行\s*日\s*期|上\s*车\s*时\s*间|行\s*程\s*时\s*间)[：:\s]*"
        r"(20[1-3][0-9])\s*[-/年.]\s*(1[0-2]|0?[1-9])\s*[-/月.]\s*(3[01]|[12][0-9]|0?[1-9])"
    ),
    re.compile(
        r"(20[1-3][0-9])\s*年\s*(1[0-2]|0?[1-9])\s*月\s*(3[01]|[12][0-9]|0?[1-9])\s*日?\s*(?:\n|\s)+\d{1,2}:\d{2}\s*开"
    ),
)
_GENERIC_DATE_PATTERN = re.compile(
    r"(20[1-3][0-9])\s*[-/年]\s*(1[0-2]|0?[1-9])\s*[-/月]\s*(3[01]|[12][0-9]|0?[1-9])\s*日?"
)
_COMPACT_YYYYMMDD_DATE_PATTERN = re.compile(
    r"(?<![0-9])(20[1-3][0-9])(0[1-9]|1[0-2])(0[1-9]|[12][0-9]|3[01])(?![0-9])"
)
_SELLER_PATTERNS = (
    re.compile(r"(?:销售方名称|销方名称|开票方|收款方|承运人|服务商)[：:\s]*([^\n\r]{2,60})"),
    re.compile(r"销\s*售\s*方\s*信\s*息[\s\S]{0,24}?名\s*称[：:\s]*([^\n\r]{2,60})"),
    re.compile(r"销\s*售\s*方[^\n]{0,12}?名\s*称[：:\s]*([^\n\r]{2,60})"),
)
_BUYER_PATTERNS = (
    re.compile(r"(?:购买方名称|购方名称)[：:\s]*([^\n\r]{2,60})"),
    re.compile(r"购\s*买\s*方\s*信\s*息[\s\S]{0,24}?名\s*称[：:\s]*([^\n\r]{2,60})"),
    re.compile(r"购\s*买\s*方[^\n]{0,12}?名\s*称[：:\s]*([^\n\r]{2,60})"),
)
_SELLER_TAX_PATTERN = re.compile(r"(?:销售方[^\n]{0,40}?纳税人识别号|销方税号|税号)[：:\s]*([A-Z0-9]{15,20})")
_ITEM_STAR_PATTERN = re.compile(r"(\*[^\*\n]{1,30}\*[^\s\n\*]{1,40})")
_ITEM_LABEL_PATTERN = re.compile(r"(?:项目名称|货物或应税劳务、服务名称|行程服务|费别)[：:\s]*([^\n\r]{2,50})")

_STATION_PAIR_MULTILINE = re.compile(r"^([\u4e00-\u9fa5]{2,8}站)\s*\n\s*([\u4e00-\u9fa5]{2,8}站)", re.MULTILINE)
_STANDALONE_STATION_LINE = re.compile(r"^\s*([\u4e00-\u9fa5]{2,8}站)\s*$", re.MULTILINE)
_STATION_LABEL_EXCLUDES = frozenset(
    {"发站", "到站", "车站", "乘车站", "到达站", "止站", "入口站", "出口站", "收费站", "始发站"}
)
_ROUTE_ARROW_PATTERN = re.compile(
    r"([\u4e00-\u9fa5]{2,10}(?:东|西|南|北)?(?:站|机场|国际机场|高铁站|火车站|客运站)?)\s*"
    r"(?:->|→|——|—|至|到)\s*"
    r"([\u4e00-\u9fa5]{2,10}(?:东|西|南|北)?(?:站|机场|国际机场|高铁站|火车站|客运站)?)"
)
_ORIGIN_DEST_PATTERN = re.compile(
    r"(?:起点|上车地点|出发地|起始地)[：:\s]*([^\n\r\|；;]{2,30})[\s\n\r\|；;]+"
    r"(?:终点|下车地点|目的地|到达地)[：:\s]*([^\n\r\|；;]{2,30})"
)
_ROUTE_BAD_TOKENS = (
    "出发地",
    "到达地",
    "达地",
    "起止日期",
    "申请时间",
    "行程时间",
    "高德",
    "滴滴",
    "打车",
    "行程单",
    "序号",
    "服务商",
)

_FULLWIDTH_TRANS = str.maketrans(
    "０１２３４５６７８９．－／：",
    "0123456789.-/:",
)


def parse_cn_uppercase_yuan(raw: str) -> str:
    """将中文财务大写金额（如 壹拾元、伍元整、贰佰叁拾肆元伍角陆分）规范为两位小数元字符串。"""
    cleaned = re.sub(r"\s+", "", raw or "").rstrip("整正")
    if not cleaned:
        return ""
    if "圆" in cleaned:
        int_part, frac_part = cleaned.split("圆", 1)
    elif "元" in cleaned:
        int_part, frac_part = cleaned.split("元", 1)
    else:
        return ""

    total_yuan = 0
    if int_part:
        section = 0
        num = 0
        seen_token = False
        for ch in int_part:
            if ch in _CN_DIGITS:
                num = _CN_DIGITS[ch]
                seen_token = True
            elif ch in _CN_UNITS:
                unit = _CN_UNITS[ch]
                section += (num if num > 0 else 1) * unit
                num = 0
                seen_token = True
            elif ch in {"万", "萬"}:
                section += num
                total_yuan += (section if section > 0 else 1) * 10000
                section = 0
                num = 0
                seen_token = True
            else:
                return ""
        if not seen_token:
            return ""
        total_yuan += section + num

    cents = total_yuan * 100
    if frac_part:
        jiao_match = re.search(r"([零〇壹贰貳叁參肆伍陆陸柒捌玖])角", frac_part)
        fen_match = re.search(r"([零〇壹贰貳叁參肆伍陆陸柒捌玖])分", frac_part)
        if jiao_match:
            cents += _CN_DIGITS[jiao_match.group(1)] * 10
        if fen_match:
            cents += _CN_DIGITS[fen_match.group(1)]
        leftover = re.sub(r"[零〇壹贰貳叁參肆伍陆陸柒捌玖][角分]|零|〇", "", frac_part)
        if leftover:
            return ""

    if cents <= 0:
        return ""
    return format_yuan(cents)


def _normalize_signed_amount(raw_num: str, *, allow_negative: bool = True) -> tuple[str, bool] | None:
    cleaned = raw_num.replace(",", "").strip()
    try:
        fen = parse_yuan(cleaned)
    except ValueError:
        return None
    if fen == 0:
        return None
    if fen < 0:
        if not allow_negative:
            return None
        return (format_yuan(fen), True)
    return (format_yuan(fen), False)


def _clean_party_name(text: str) -> str:
    cleaned = re.split(r"(?:纳税人识别号|统一社会信用代码|税号|\s{2,})", text.strip())[0]
    return cleaned.strip(" ：:\t\r\n")[:80]


def _extract_amount(text: str, *, red_hint: bool) -> tuple[str, bool]:
    # Priority 1: 价税合计 / （小写）——支持汉字间距与前置/后置货币符号
    for pattern in _TOTAL_PRI1_PATTERNS:
        matches = pattern.findall(text)
        for candidate in reversed(matches):
            normalized = _normalize_signed_amount(candidate)
            if normalized is not None:
                return normalized[0], (normalized[1] or red_hint)

    # Priority 2: 明确总金额关键词（不含泛泛“合计”多列税额行）
    for pattern in _TOTAL_PRI2_PATTERNS:
        matches = pattern.findall(text)
        for candidate in reversed(matches):
            normalized = _normalize_signed_amount(candidate)
            if normalized is not None:
                return normalized[0], (normalized[1] or red_hint)

    # Priority 3: 若存在“合 计 355.83¥ 10.67¥”，取该行绝对值最大的列，绝不误取税额列
    sum_candidates: list[tuple[int, str, bool]] = []
    for line in text.splitlines():
        if _SUM_LINE_KEYWORD.search(line):
            for match in _DECIMAL_AMOUNT_RE.findall(line):
                norm = _normalize_signed_amount(match)
                if norm is not None:
                    sum_candidates.append((abs(parse_yuan(norm[0])), norm[0], norm[1]))
    if sum_candidates:
        sum_candidates.sort(key=lambda item: item[0])
        _, chosen, is_neg = sum_candidates[-1]
        return chosen, (is_neg or red_hint)

    # Priority 4: 全文所有带 ¥/￥ 的金额（前缀或后缀），取最大金额
    yen_candidates: list[tuple[int, str, bool]] = []
    for g1, g2 in _YEN_ANY_PATTERN.findall(text):
        norm = _normalize_signed_amount(g1 or g2)
        if norm is not None:
            yen_candidates.append((abs(parse_yuan(norm[0])), norm[0], norm[1]))
    if yen_candidates:
        yen_candidates.sort(key=lambda item: item[0])
        _, chosen, is_neg = yen_candidates[-1]
        return chosen, (is_neg or red_hint)

    # Priority 5: 纸质机打出租车票（排除单价/余额/原额行的 "XX.XX元"，取最大值）
    lines = text.splitlines()
    yuan_candidates: list[tuple[int, str]] = []
    for idx, line in enumerate(lines):
        if _NON_TOTAL_RECEIPT_PREFIX.search(line):
            continue
        if idx > 0 and _NON_TOTAL_RECEIPT_PREFIX.search(lines[idx - 1]) and len(lines[idx - 1].strip()) <= 8:
            continue
        for match in _YUAN_RECEIPT_PATTERN.findall(line):
            norm = _normalize_signed_amount(match, allow_negative=False)
            if norm is not None:
                yuan_candidates.append((parse_yuan(norm[0]), norm[0]))
    if yuan_candidates:
        yuan_candidates.sort(key=lambda item: item[0])
        return yuan_candidates[-1][1], red_hint

    # Priority 6: 中文财务大写金额（如定额发票 壹拾元、伍元整）
    cn_candidates: list[tuple[int, str]] = []
    for raw_cn in _CN_UPPER_AMOUNT_RE.findall(text):
        parsed_cn = parse_cn_uppercase_yuan(raw_cn)
        if parsed_cn:
            cn_candidates.append((parse_yuan(parsed_cn), parsed_cn))
    if cn_candidates:
        cn_candidates.sort(key=lambda item: item[0])
        return cn_candidates[-1][1], red_hint

    # Priority 7: 无小数点的整数金额标签或整数“X元”（适用于过路费、客运汽车票）
    int_candidates: list[tuple[int, str]] = []
    for match in _LABELED_INT_AMOUNT_RE.findall(text):
        norm = _normalize_signed_amount(match, allow_negative=False)
        if norm is not None:
            int_candidates.append((parse_yuan(norm[0]), norm[0]))
    if not int_candidates:
        for line in lines:
            if _NON_TOTAL_INT_EXCLUDE.search(line):
                continue
            for match in _STANDALONE_INT_YUAN_RE.findall(line):
                norm = _normalize_signed_amount(match, allow_negative=False)
                if norm is not None:
                    int_candidates.append((parse_yuan(norm[0]), norm[0]))
    if int_candidates:
        int_candidates.sort(key=lambda item: item[0])
        return int_candidates[-1][1], red_hint

    # Priority 8: 收费/客运/机打票据独立行十进制金额（无货币符号，如 OCR 表格孤立行 "43.00" / "35.00" / "24.0"）
    ticket_ctx = any(k in text for k in ("发票", "客运", "通行", "入口", "出口", "票价", "收费", "TAXI", "铁路"))
    if ticket_ctx:
        dec_line_candidates: list[tuple[int, str]] = []
        for idx, line in enumerate(lines):
            if _NON_TOTAL_RECEIPT_PREFIX.search(line):
                continue
            if idx > 0 and _NON_TOTAL_RECEIPT_PREFIX.search(lines[idx - 1]) and len(lines[idx - 1].strip()) <= 8:
                continue
            m_dec = _STANDALONE_DECIMAL_RE.fullmatch(line)
            if m_dec:
                norm = _normalize_signed_amount(m_dec.group(1), allow_negative=False)
                if norm is not None:
                    dec_line_candidates.append((parse_yuan(norm[0]), norm[0]))
        if dec_line_candidates:
            dec_line_candidates.sort(key=lambda item: item[0])
            return dec_line_candidates[-1][1], red_hint

    # Priority 9: 过路费/公路客运孤立整数金额（1..999，排除年份与零开头编号）
    if any(k in text for k in ("入口", "出口", "客运", "通行费", "票价")):
        standalone_ints: list[tuple[int, str]] = []
        for line in lines:
            m_int = _STANDALONE_INT_LINE_RE.fullmatch(line)
            if not m_int:
                continue
            val = int(m_int.group(1))
            if 1 <= val <= 999:
                norm = _normalize_signed_amount(str(val), allow_negative=False)
                if norm is not None:
                    standalone_ints.append((parse_yuan(norm[0]), norm[0]))
        if standalone_ints:
            standalone_ints.sort(key=lambda item: item[0])
            return standalone_ints[-1][1], red_hint

    return "", red_hint


def _extract_date_from_patterns(text: str, patterns: tuple[re.Pattern[str], ...]) -> str:
    for pattern in patterns:
        match = pattern.search(text)
        if not match:
            continue
        year, month, day = (int(match.group(1)), int(match.group(2)), int(match.group(3)))
        try:
            return date(year, month, day).isoformat()
        except ValueError:
            continue
    return ""


def _extract_seller(text: str) -> str:
    for pattern in _SELLER_PATTERNS:
        match = pattern.search(text)
        if match:
            cleaned = _clean_party_name(match.group(1))
            if cleaned and not cleaned.startswith("名称"):
                return cleaned
    for known in ("中国铁路", "铁路12306", "滴滴出行", "高德打车", "曹操出行", "首汽约车"):
        if known in text:
            return known
    return ""


def _extract_buyer(text: str) -> str:
    for pattern in _BUYER_PATTERNS:
        match = pattern.search(text)
        if match:
            cleaned = _clean_party_name(match.group(1))
            if cleaned:
                return cleaned
    return ""


def _valid_route_endpoints(start: str, end: str) -> bool:
    if not start or not end or start == end:
        return False
    combined = f"{start} {end}"
    if any(tok in combined for tok in _ROUTE_BAD_TOKENS):
        return False
    if re.search(r"\d{4}-\d{2}-\d{2}", combined):
        return False
    return True


def _extract_route(text: str) -> str:
    station_pair = _STATION_PAIR_MULTILINE.search(text)
    if station_pair:
        s, e = station_pair.group(1).strip(), station_pair.group(2).strip()
        if _valid_route_endpoints(s, e):
            return f"{s} -> {e}"[:80]

    origin_dest = _ORIGIN_DEST_PATTERN.search(text)
    if origin_dest:
        s = origin_dest.group(1).strip()
        e = origin_dest.group(2).strip()
        if _valid_route_endpoints(s, e):
            return f"{s} -> {e}"[:80]

    for s_raw, e_raw in _ROUTE_ARROW_PATTERN.findall(text):
        s, e = s_raw.strip(), e_raw.strip()
        if _valid_route_endpoints(s, e):
            return f"{s} -> {e}"[:80]

    standalone_stations: list[str] = []
    for st in _STANDALONE_STATION_LINE.findall(text):
        cleaned = st.strip()
        if cleaned in _STATION_LABEL_EXCLUDES or any(tok in cleaned for tok in _ROUTE_BAD_TOKENS):
            continue
        if cleaned not in standalone_stations:
            standalone_stations.append(cleaned)
    if len(standalone_stations) >= 2 and _valid_route_endpoints(standalone_stations[0], standalone_stations[1]):
        return f"{standalone_stations[0]} -> {standalone_stations[1]}"[:80]

    return ""


def _extract_items(text: str, *, is_refund_fee: bool) -> tuple[str, tuple[str, ...]]:
    seen: list[str] = []
    for match in _ITEM_STAR_PATTERN.findall(text):
        cleaned = match.strip()
        if cleaned and cleaned not in seen:
            seen.append(cleaned)
    if not seen:
        label_match = _ITEM_LABEL_PATTERN.search(text)
        if label_match:
            candidate = label_match.group(1).strip()
            if candidate and not candidate.startswith("单"):
                seen.append(candidate)
    if not seen:
        if "滴滴出行" in text or "网约车" in text or "高德打车" in text:
            seen.append("网约车客运服务")
        elif "中国铁路" in text or "12306" in text or "铁路电子客票" in text:
            seen.append("铁路退票费" if is_refund_fee else "铁路旅客运输服务")
        elif "定额发票" in text:
            seen.append("定额发票")
        elif "通行费" in text or ("入口" in text and "出口" in text):
            seen.append("高速公路通行费")
        elif "电子客票" in text or "FLIGHT" in text:
            seen.append("航空客运服务")
        elif "客运" in text:
            seen.append("公路客运服务")
        elif "车号" in text and any(k in text for k in ("里程", "TAXI", "车费发票")):
            seen.append("出租车客运服务")
    return ("；".join(seen)[:200], tuple(seen))


def extract_fields_from_text(text: str) -> ExtractedTextFields:
    """从版式文本中尽量抽取结构化发票与行程字段，不编造缺失字段。"""
    normalized_text = text.replace("\u3000", " ").translate(_FULLWIDTH_TRANS).strip()
    # 中文 OCR 常在小数点后误插空格（如 "10. 43" -> "10.43"）
    normalized_text = re.sub(r"(?<=\d)\.\s+(?=\d{2}(?!\d))", ".", normalized_text)
    if not normalized_text:
        return {
            "invoice_number": "",
            "invoice_code": "",
            "amount": "",
            "issue_date": "",
            "ride_date": "",
            "seller": "",
            "seller_tax_id": "",
            "buyer": "",
            "item_name": "",
            "item_names": (),
            "travel_route": "",
            "is_refund_fee": False,
            "is_red_invoice": False,
            "confidence": "none",
        }

    red_hint = bool(_RED_INVOICE_RE.search(normalized_text))
    is_refund_fee = bool(_REFUND_FEE_RE.search(normalized_text))

    invoice_number = ""
    for pattern in _NUMBER_PATTERNS:
        match = pattern.search(normalized_text)
        if match:
            invoice_number = match.group(1).strip()
            break
    if not invoice_number and "发票" in normalized_text:
        fallback_20 = _DIGITAL_20_FALLBACK.search(normalized_text)
        if fallback_20:
            invoice_number = fallback_20.group(1).strip()

    code_match = _CODE_PATTERN.search(normalized_text)
    invoice_code = code_match.group(1).strip() if code_match else ""
    has_ticket_context = any(k in normalized_text for k in ("发票", "客运", "机打", "发票联"))
    if not invoice_code and has_ticket_context:
        code_12 = _PAPER_CODE_12_FALLBACK.search(normalized_text)
        if code_12:
            invoice_code = code_12.group(1).strip()

    if not invoice_number and (
        invoice_code or any(k in normalized_text for k in ("发票号码", "定额发票", "机打发票", "发票联", "客运专用发票"))
    ):
        for pat in (_PAPER_8_FALLBACK_LINE, _PAPER_8_FALLBACK_ANY):
            for cand in pat.findall(normalized_text):
                if _YYYYMMDD_DATE_RE.fullmatch(cand):
                    continue
                if invoice_code and cand in invoice_code:
                    continue
                invoice_number = cand.strip()
                break
            if invoice_number:
                break
    amount, is_red_invoice = _extract_amount(normalized_text, red_hint=red_hint)
    issue_date = _extract_date_from_patterns(
        normalized_text,
        (_LABELED_ISSUE_DATE_PATTERN, _GENERIC_DATE_PATTERN, _COMPACT_YYYYMMDD_DATE_PATTERN),
    )
    ride_date = _extract_date_from_patterns(normalized_text, _LABELED_RIDE_DATE_PATTERNS)
    seller = _extract_seller(normalized_text)
    buyer = _extract_buyer(normalized_text)
    tax_match = _SELLER_TAX_PATTERN.search(normalized_text)
    seller_tax_id = tax_match.group(1).strip() if tax_match else ""
    item_name, item_names = _extract_items(normalized_text, is_refund_fee=is_refund_fee)
    travel_route = _extract_route(normalized_text)

    if invoice_number and amount:
        confidence = "high"
    elif amount and (issue_date or ride_date or seller or travel_route):
        confidence = "medium"
    elif amount or invoice_number or issue_date or seller or travel_route:
        confidence = "low"
    else:
        confidence = "none"

    return {
        "invoice_number": invoice_number,
        "invoice_code": invoice_code,
        "amount": amount,
        "issue_date": issue_date,
        "ride_date": ride_date,
        "seller": seller,
        "seller_tax_id": seller_tax_id,
        "buyer": buyer,
        "item_name": item_name,
        "item_names": item_names,
        "travel_route": travel_route,
        "is_refund_fee": is_refund_fee,
        "is_red_invoice": is_red_invoice,
        "confidence": confidence,
    }
