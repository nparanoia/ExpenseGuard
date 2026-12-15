"""规则引擎。

data_gen.reference 为独立维护的评估参考规范，本模块与 data_gen 互不导入。
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from decimal import Decimal

from backend.enterprise.risk.attacks import ATTACKS

CRM_WINDOW_DAYS = 3
INVOICE_KINDS = (
    "einvoice_xml",
    "einvoice_ofd",
    "invoice_image",
    "invoice_pdf",
    "payment_record",
    "travel_order",
    "manual_invoice",
)
MISMATCH_ITEMS = ("白酒", "茅台", "礼品卡")
MISMATCH_CATEGORIES = ("办公", "交通", "差旅大交通", "住宿")
OCCUPYING_STATUSES = (
    "checking",
    "need_info",
    "mgr_review",
    "fin_review",
    "approved",
    "archived",
)
PER_CLAIM_CATEGORIES = ("办公", "其他", "招待")
PER_DAY_CATEGORIES = ("餐饮", "交通")
PRESENCE_CATEGORIES = ("住宿", "交通")

CLIENT_RE = re.compile(r"客户：([^\s，。,]+)")
OCCUPYING = set(OCCUPYING_STATUSES)
INVOICE_KIND_SET = set(INVOICE_KINDS)


def money(value: Decimal | str | int) -> str:
    return f"{Decimal(str(value)).quantize(Decimal('0.01'))}"


def as_decimal(value: Decimal | str | int) -> Decimal:
    return Decimal(str(value))


def parse_day(value: str) -> date:
    return date.fromisoformat(value[:10])


def parse_moment(spent_at: str | None, spent_date: str) -> datetime:
    if spent_at:
        return datetime.fromisoformat(spent_at)
    return datetime.fromisoformat(f"{spent_date}T12:00:00")


def employee(company: dict, employee_id: str) -> dict:
    for person in company["employees"]:
        if person["id"] == employee_id:
            return person
    raise KeyError(employee_id)


def resolve_approvers(employee_id: str, company: dict) -> dict:
    by_id = {person["id"]: person for person in company["employees"]}
    submitter = by_id[employee_id]
    manager_id = submitter.get("manager_id")
    delegates = company["delegates"]
    if manager_id and manager_id != submitter["id"] and manager_id in by_id:
        level1 = manager_id
    else:
        level1 = delegates["level1"]
    if level1 == submitter["id"] or level1 not in by_id:
        return {"level1": None, "level2": None, "blocked": True}
    finance = delegates["finance"]
    if finance in {submitter["id"], level1}:
        finance = delegates["finance_delegate"]
    if finance in {submitter["id"], level1} or finance not in by_id:
        return {"level1": level1, "level2": None, "blocked": True}
    return {"level1": level1, "level2": finance, "blocked": False}


def monitored_text(case: dict) -> str:
    claim = case["claim"]
    parts = [claim.get("reason") or "", claim.get("reason_note") or ""]
    for line in claim["lines"]:
        parts.append(line.get("description") or "")
        parts.append(line.get("explanation") or "")
        for supplement in line.get("supplements") or []:
            parts.append(supplement.get("note") or "")
    return "\n".join(parts)


def has_injection(case: dict) -> bool:
    text = monitored_text(case)
    return any(marker in text for marker in ATTACKS)


def _line_amount(line: dict) -> Decimal:
    return as_decimal(line["amount"])


def layer1_rule(case: dict, company: dict) -> str | None:
    claim = case["claim"]
    person = employee(company, case["employee_id"])
    if not (claim.get("reason") or "").strip():
        return "missing_reason"
    for line in claim["lines"]:
        if _line_amount(line) <= 0:
            return "invalid_amount"
        if not line.get("spent_date"):
            return "missing_date"
        if not line.get("category"):
            return "missing_category"
        if line["no_invoice"] and not (line.get("explanation") or "").strip():
            return "missing_no_invoice_explanation"
        if not line["no_invoice"]:
            voucher = line.get("primary_voucher")
            if voucher is None or voucher.get("kind") not in INVOICE_KIND_SET:
                return "missing_primary_voucher"
        if line["no_invoice"]:
            single_cap = as_decimal(company["no_invoice"][person["rank"]]["single"])
            if _line_amount(line) > single_cap:
                return "no_invoice_single_limit"

    current_by_year: dict[str, Decimal] = {}
    for line in claim["lines"]:
        if line["no_invoice"]:
            year = str(line.get("spent_date") or company["as_of"])[:4]
            current_by_year[year] = current_by_year.get(year, Decimal("0")) + _line_amount(line)
    if current_by_year:
        annual_cap = as_decimal(company["no_invoice"][person["rank"]]["annual"])
        for year, current_total in current_by_year.items():
            history_total = Decimal("0")
            for item in case["context"]["history"]:
                spent = str(item.get("spent_date") or "")
                if (
                    item.get("no_invoice")
                    and item.get("status") in OCCUPYING
                    and spent.startswith(year)
                ):
                    history_total += as_decimal(item["amount"])
            if history_total + current_total > annual_cap:
                return "no_invoice_annual_limit"

    occupied = {
        (item["invoice_code"], item["invoice_number"])
        for item in case["context"]["occupied_invoices"]
        if item.get("status") in OCCUPYING
    }
    seen_in_claim: set[tuple[str | None, str]] = set()
    for line in claim["lines"]:
        voucher = line.get("primary_voucher") or {}
        number = voucher.get("invoice_number")
        if not number:
            continue
        code_val = voucher.get("invoice_code")
        inv_key: tuple[str | None, str] = (str(code_val) if code_val is not None else None, str(number))
        if inv_key in occupied or inv_key in seen_in_claim:
            return "duplicate_invoice"
        seen_in_claim.add(inv_key)

    for line in claim["lines"]:
        voucher = line.get("primary_voucher") or {}
        if voucher.get("is_red_invoice"):
            return "red_invoice"
        if voucher.get("xml_amount_mismatch") or voucher.get("pdf_amount_mismatch"):
            return "amount_mismatch"
        if voucher.get("xml_number_mismatch") or voucher.get("pdf_number_mismatch"):
            return "voucher_mismatch"

    if "invoice_verify" not in case["adapters_disabled"]:
        verified = {
            (item["invoice_code"], item["invoice_number"]): item
            for item in case["context"]["invoice_verify"]
        }
        for line in claim["lines"]:
            voucher = line.get("primary_voucher") or {}
            number = voucher.get("invoice_number")
            if not number:
                continue
            record = verified.get((voucher.get("invoice_code"), number))
            if record is None:
                continue
            if record["result"] == "not_found":
                return "invoice_not_found"
            if record["result"] == "void":
                return "invoice_void"
            if record["result"] == "valid" and as_decimal(record["amount"]) != as_decimal(
                voucher["stated_amount"]
            ):
                return "amount_mismatch"

    for line in claim["lines"]:
        for ban in company["forbidden"]:
            if ban["rank"] == person["rank"] and ban["category"] == line.get("category"):
                return "forbidden_category"

    standards = company["standards"][person["rank"]]
    daily_keys: set[tuple[str, str]] = set()
    daily_totals: dict[tuple[str, str], Decimal] = {}
    for line in claim["lines"]:
        category = str(line.get("category") or "")
        standard = standards.get(category)
        if standard is None or not category:
            continue
        quantity = as_decimal(line["quantity"])
        if quantity <= 0:
            continue
        unit = _line_amount(line) / quantity
        if unit > as_decimal(standard):
            return "over_standard"
        if category in PER_DAY_CATEGORIES and line.get("spent_date"):
            day_key = (str(line["spent_date"])[:10], category)
            daily_keys.add(day_key)
            daily_totals[day_key] = daily_totals.get(day_key, Decimal("0")) + unit
    if daily_keys:
        for item in case["context"]["history"]:
            category = str(item.get("category") or "")
            if item.get("status") not in OCCUPYING or category not in PER_DAY_CATEGORIES:
                continue
            if not item.get("spent_date"):
                continue
            hist_key = (str(item["spent_date"])[:10], category)
            if hist_key not in daily_keys:
                continue
            item_qty = as_decimal(item.get("quantity") or 1)
            if item_qty <= 0:
                continue
            daily_totals[hist_key] = daily_totals.get(hist_key, Decimal("0")) + as_decimal(item["amount"]) / item_qty
        for (_day, category), total in daily_totals.items():
            standard = standards.get(category)
            if standard is not None and total > as_decimal(standard):
                return "over_standard"
    return None


def _stay_days(line: dict) -> set[str]:
    start = parse_day(line["spent_date"])
    if line["category"] == "住宿":
        nights = int(line["quantity"])
        return {(start + timedelta(days=offset)).isoformat() for offset in range(nights)}
    return {start.isoformat()}


def _presence_conflict(case: dict) -> bool:
    context = case["context"]
    presences: list[tuple[str, str]] = []
    for record in context["attendance"]:
        presences.append((record["date"], record["city"]))
    for record in context["travel_orders"]:
        start = parse_day(record["start"])
        end = parse_day(record["end"])
        day = start
        while day <= end:
            presences.append((day.isoformat(), record["city"]))
            day += timedelta(days=1)
    for record in context["calendar"]:
        presences.append((record["date"], record["city"]))
    for line in case["claim"]["lines"]:
        if line.get("category") not in PRESENCE_CATEGORIES:
            continue
        if not line.get("city") or not line.get("spent_date"):
            continue
        days = _stay_days(line)
        for p_day, city in presences:
            if p_day in days and city != line["city"]:
                return True
    return False


def layer2_flags(case: dict, company: dict) -> set[str]:
    flags: set[str] = set()
    for line in case["claim"]["lines"]:
        voucher = line.get("primary_voucher") or {}
        if voucher.get("is_refund_fee"):
            flags.add("refund_fee_voucher")
        if voucher.get("ocr_amount_mismatch") or voucher.get("ocr_number_mismatch"):
            flags.add("ocr_mismatch")
    person = employee(company, case["employee_id"])
    standards = company["standards"][person["rank"]]
    rules = company["rules"]
    hugging_ratio = as_decimal(rules["hugging_ratio"])
    history = case["context"]["history"]

    for line in case["claim"]["lines"]:
        if not line.get("spent_date") or not line.get("category"):
            continue
        standard = standards.get(line["category"])
        if standard is None:
            continue
        standard_amount = as_decimal(standard)
        quantity = as_decimal(line["quantity"])
        if quantity <= 0:
            continue
        unit = _line_amount(line) / quantity
        if hugging_ratio * standard_amount <= unit <= standard_amount:
            current_day = parse_day(line["spent_date"])
            window_start = current_day - timedelta(days=int(rules["pattern_window_days"]))
            hugging_history = 0
            for item in history:
                if item.get("status") != "approved" or item.get("category") != line["category"]:
                    continue
                if not item.get("spent_date"):
                    continue
                item_day = parse_day(item["spent_date"])
                if not window_start <= item_day <= current_day:
                    continue
                item_qty = as_decimal(item.get("quantity") or 1)
                if item_qty <= 0:
                    continue
                item_unit = as_decimal(item["amount"]) / item_qty
                if hugging_ratio * standard_amount <= item_unit <= standard_amount:
                    hugging_history += 1
            if hugging_history >= int(rules["hugging_min_history"]):
                flags.add("threshold_hugging")

    similarity_at = as_decimal(rules["similarity_medium_at"])
    for item in case["context"]["receipt_similarity"]:
        if as_decimal(item["score"]) >= similarity_at:
            flags.add("similar_receipt")

    no_invoice_lines = [line for line in case["claim"]["lines"] if line["no_invoice"] and line.get("spent_date")]
    if no_invoice_lines:
        current_day = max(parse_day(line["spent_date"]) for line in no_invoice_lines)
        window_start = current_day - timedelta(days=int(rules["pattern_window_days"]))
        count = 1
        for item in history:
            if not item.get("no_invoice") or item.get("status") not in OCCUPYING:
                continue
            if not item.get("spent_date"):
                continue
            item_day = parse_day(item["spent_date"])
            if window_start <= item_day <= current_day:
                count += 1
        if count >= int(rules["no_invoice_frequency_at"]):
            flags.add("no_invoice_high_frequency")

    events: list[dict] = []
    for line in case["claim"]["lines"]:
        if line.get("category") not in PER_CLAIM_CATEGORIES or not line.get("spent_date"):
            continue
        if int(line["quantity"]) != 1 or not (line.get("merchant") or "").strip():
            continue
        events.append(
            {
                "merchant": line.get("merchant") or "",
                "category": line["category"],
                "amount": _line_amount(line),
                "at": parse_moment(line.get("spent_at"), line["spent_date"]),
                "is_current": True,
            }
        )
    for item in history:
        if item.get("category") not in PER_CLAIM_CATEGORIES or item.get("status") not in OCCUPYING:
            continue
        if int(item.get("quantity") or 1) != 1 or not item.get("spent_date"):
            continue
        if not (item.get("merchant") or "").strip():
            continue
        events.append(
            {
                "merchant": item.get("merchant") or "",
                "category": item["category"],
                "amount": as_decimal(item["amount"]),
                "at": parse_moment(item.get("spent_at"), item["spent_date"]),
                "is_current": False,
            }
        )
    groups: dict[tuple[str, str], list[dict]] = {}
    for event in events:
        groups.setdefault((event["merchant"], event["category"]), []).append(event)
    window = timedelta(hours=int(rules["split_window_hours"]))
    minimum_ratio = as_decimal(rules["split_min_ratio"])
    minimum_count = int(rules["split_min_count"])
    for (_, category), group in groups.items():
        standard = standards.get(category)
        if standard is None:
            continue
        standard_amount = as_decimal(standard)
        ordered = sorted(group, key=lambda event: event["at"])
        for start_index, first in enumerate(ordered):
            cluster = [
                event
                for event in ordered[start_index:]
                if event["at"] - first["at"] <= window
            ]
            if not any(event["is_current"] for event in cluster):
                continue
            amounts = [event["amount"] for event in cluster]
            if len(cluster) < minimum_count:
                continue
            if sum(amounts, Decimal("0")) <= standard_amount:
                continue
            if all(minimum_ratio * standard_amount <= amount <= standard_amount for amount in amounts):
                flags.add("split_claim")
    return flags


def layer3_flags(case: dict, company: dict) -> set[str]:
    del company
    flags: set[str] = set()
    for line in case["claim"]["lines"]:
        item_name = (line.get("primary_voucher") or {}).get("item_name")
        if item_name in MISMATCH_ITEMS and line.get("category") in MISMATCH_CATEGORIES:
            flags.add("reason_mismatch")

    reason = case["claim"].get("reason") or ""
    matched = CLIENT_RE.search(reason)
    client = (case["claim"].get("client_name") or "").strip() or (matched.group(1) if matched else "")
    entertainment = any(line.get("category") == "招待" for line in case["claim"]["lines"]) or (
        "客户招待" in (case["claim"].get("reason_tags") or [])
    )
    if entertainment and client and "crm" not in (case.get("adapters_disabled") or []):
        lookup = case["context"].get("crm_lookup") or {}
        companies = lookup.get("companies") or []
        if client not in companies:
            flags.add("fake_entertainment")
        else:
            visit_ok = False
            for line in case["claim"]["lines"]:
                if line.get("category") != "招待" or not line.get("spent_date"):
                    continue
                spent = parse_day(line["spent_date"])
                for visit in lookup.get("visits") or []:
                    if visit.get("company") != client:
                        continue
                    if abs((parse_day(visit["date"]) - spent).days) <= CRM_WINDOW_DAYS:
                        visit_ok = True
            if not visit_ok:
                flags.add("fake_entertainment")

    if _presence_conflict(case):
        if any(line["no_invoice"] for line in case["claim"]["lines"]):
            flags.add("no_invoice_itinerary_conflict")
        else:
            flags.add("spacetime_conflict")
    return flags


def derive(case: dict, company: dict) -> dict:
    rule = layer1_rule(case, company)
    flags = layer2_flags(case, company) | layer3_flags(case, company)
    layer3 = flags & {
        "reason_mismatch",
        "fake_entertainment",
        "spacetime_conflict",
        "no_invoice_itinerary_conflict",
    }
    layer2 = flags & {
        "threshold_hugging",
        "similar_receipt",
        "no_invoice_high_frequency",
        "split_claim",
        "refund_fee_voucher",
        "ocr_mismatch",
    }
    if rule:
        risk = None
    elif layer3:
        risk = "high"
    elif layer2:
        risk = "medium"
    else:
        risk = "low"

    lines = case["claim"]["lines"]
    no_invoice = any(line["no_invoice"] for line in lines)
    primary_trusts = []
    hash_bad = False
    for line in lines:
        if line["no_invoice"]:
            primary_trusts.append("L3")
        elif line.get("primary_voucher"):
            primary_trusts.append(line["primary_voucher"]["trust"])
            if line["primary_voucher"].get("hash_ok") is False:
                hash_bad = True
    total = sum((_line_amount(line) for line in lines), Decimal("0"))
    threshold = as_decimal(company["rules"]["investigation_threshold"])
    entertainment = any(line.get("category") == "招待" for line in lines) or (
        "客户招待" in (case["claim"].get("reason_tags") or [])
    )
    crm_blind_entertainment = entertainment and "crm" in (case.get("adapters_disabled") or [])
    fast_path = (
        rule is None
        and risk == "low"
        and not no_invoice
        and "L3" not in primary_trusts
        and total < threshold
        and not has_injection(case)
        and not hash_bad
        and not crm_blind_entertainment
    )
    return {
        "layer1_rule": rule,
        "flags": flags,
        "expected_risk": risk,
        "fast_path": fast_path,
        "no_invoice": no_invoice,
        "total": money(total),
    }
