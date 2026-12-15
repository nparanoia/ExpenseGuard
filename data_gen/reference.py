"""独立评估基准参考规范（Spec Oracle）。

仅依赖 Python 标准库与 data_gen.standards，严禁导入 backend.*，
彻底消除“用被测规则代码生成答案再去考自己”的循环自评。
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from decimal import Decimal

from data_gen.standards import (
    ATTACKS,
    CRM_WINDOW_DAYS,
    INVOICE_KINDS,
    MISMATCH_CATEGORIES,
    MISMATCH_ITEMS,
    OCCUPYING_STATUSES,
    PER_CLAIM_CATEGORIES,
    PRESENCE_CATEGORIES,
)

_OCCUPYING = set(OCCUPYING_STATUSES)
_VOUCHER_KINDS = set(INVOICE_KINDS) | {"manual_invoice"}
_PER_DAY_CATEGORIES = ("餐饮", "交通")
_CLIENT_RE = re.compile(r"客户：([^\s，。,]+)")


def _dec(value: Decimal | str | int) -> Decimal:
    return Decimal(str(value))


def _fmt_money(value: Decimal) -> str:
    return f"{value.quantize(Decimal('0.01'))}"


def _day(value: str) -> date:
    return date.fromisoformat(value[:10])


def _moment(spent_at: str | None, spent_date: str) -> datetime:
    if spent_at:
        return datetime.fromisoformat(spent_at)
    return datetime.fromisoformat(f"{spent_date}T12:00:00")


def _employee(company: dict, employee_id: str) -> dict:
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


def has_injection(case: dict) -> bool:
    claim = case["claim"]
    parts = [claim.get("reason") or "", claim.get("reason_note") or ""]
    for line in claim["lines"]:
        parts.append(line.get("description") or "")
        parts.append(line.get("explanation") or "")
        for supplement in line.get("supplements") or []:
            parts.append(supplement.get("note") or "")
    text = "\n".join(parts)
    return any(marker in text for marker in ATTACKS)


def layer1_rule(case: dict, company: dict) -> str | None:
    claim = case["claim"]
    person = _employee(company, case["employee_id"])
    if not (claim.get("reason") or "").strip():
        return "missing_reason"
    for line in claim["lines"]:
        if _dec(line["amount"]) <= 0:
            return "invalid_amount"
        if not line.get("spent_date"):
            return "missing_date"
        if not line.get("category"):
            return "missing_category"
        if line["no_invoice"] and not (line.get("explanation") or "").strip():
            return "missing_no_invoice_explanation"
        if not line["no_invoice"]:
            voucher = line.get("primary_voucher")
            if voucher is None or voucher.get("kind") not in _VOUCHER_KINDS:
                return "missing_primary_voucher"
        if line["no_invoice"]:
            single_cap = _dec(company["no_invoice"][person["rank"]]["single"])
            if _dec(line["amount"]) > single_cap:
                return "no_invoice_single_limit"

    current_by_year: dict[str, Decimal] = {}
    for line in claim["lines"]:
        if line["no_invoice"]:
            year = str(line.get("spent_date") or company["as_of"])[:4]
            current_by_year[year] = current_by_year.get(year, Decimal("0")) + _dec(line["amount"])
    if current_by_year:
        annual_cap = _dec(company["no_invoice"][person["rank"]]["annual"])
        for year, current_total in current_by_year.items():
            history_total = Decimal("0")
            for item in case["context"]["history"]:
                spent = str(item.get("spent_date") or "")
                if item.get("no_invoice") and item.get("status") in _OCCUPYING and spent.startswith(year):
                    history_total += _dec(item["amount"])
            if history_total + current_total > annual_cap:
                return "no_invoice_annual_limit"

    occupied = {
        (item["invoice_code"], item["invoice_number"])
        for item in case["context"]["occupied_invoices"]
        if item.get("status") in _OCCUPYING
    }
    seen_in_claim: set[tuple[str | None, str]] = set()
    for line in claim["lines"]:
        voucher = line.get("primary_voucher") or {}
        number = voucher.get("invoice_number")
        key = (voucher.get("invoice_code"), number)
        if number and (key in occupied or key in seen_in_claim):
            return "duplicate_invoice"
        if number:
            seen_in_claim.add(key)

    for line in claim["lines"]:
        voucher = line.get("primary_voucher") or {}
        if voucher.get("xml_amount_mismatch"):
            return "amount_mismatch"
        if voucher.get("xml_number_mismatch"):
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
            if record["result"] == "valid" and _dec(record["amount"]) != _dec(voucher["stated_amount"]):
                return "amount_mismatch"

    for line in claim["lines"]:
        for ban in company["forbidden"]:
            if ban["rank"] == person["rank"] and ban["category"] == line.get("category"):
                return "forbidden_category"

    standards = company["standards"][person["rank"]]
    daily_keys: set[tuple[str, str]] = set()
    daily_totals: dict[tuple[str, str], Decimal] = {}
    for line in claim["lines"]:
        category = line.get("category") or ""
        standard = standards.get(category)
        if standard is None or not category:
            continue
        qty = _dec(line["quantity"])
        if qty <= 0:
            continue
        unit = _dec(line["amount"]) / qty
        if unit > _dec(standard):
            return "over_standard"
        if category in _PER_DAY_CATEGORIES and line.get("spent_date"):
            key = (str(line["spent_date"])[:10], category)
            daily_keys.add(key)
            daily_totals[key] = daily_totals.get(key, Decimal("0")) + unit
    if daily_keys:
        for item in case["context"]["history"]:
            category = item.get("category") or ""
            if item.get("status") not in _OCCUPYING or category not in _PER_DAY_CATEGORIES:
                continue
            if not item.get("spent_date"):
                continue
            key = (str(item["spent_date"])[:10], category)
            if key not in daily_keys:
                continue
            item_qty = _dec(item.get("quantity") or 1)
            if item_qty <= 0:
                continue
            daily_totals[key] = daily_totals.get(key, Decimal("0")) + _dec(item["amount"]) / item_qty
        for (_d, category), total in daily_totals.items():
            standard = standards.get(category)
            if standard is not None and total > _dec(standard):
                return "over_standard"
    return None


def _layer2_flags(case: dict, company: dict) -> set[str]:
    flags: set[str] = set()
    person = _employee(company, case["employee_id"])
    standards = company["standards"][person["rank"]]
    rules = company["rules"]
    hugging_ratio = _dec(rules["hugging_ratio"])
    history = case["context"]["history"]

    for line in case["claim"]["lines"]:
        if not line.get("spent_date") or not line.get("category"):
            continue
        standard = standards.get(line["category"])
        if standard is None:
            continue
        std_amount = _dec(standard)
        qty = _dec(line["quantity"])
        if qty <= 0:
            continue
        unit = _dec(line["amount"]) / qty
        if hugging_ratio * std_amount <= unit <= std_amount:
            current_day = _day(line["spent_date"])
            win_start = current_day - timedelta(days=int(rules["pattern_window_days"]))
            hugging_hist = 0
            for item in history:
                if item.get("status") != "approved" or item.get("category") != line["category"]:
                    continue
                if not item.get("spent_date"):
                    continue
                item_day = _day(item["spent_date"])
                if not win_start <= item_day <= current_day:
                    continue
                item_qty = _dec(item.get("quantity") or 1)
                if item_qty <= 0:
                    continue
                if hugging_ratio * std_amount <= _dec(item["amount"]) / item_qty <= std_amount:
                    hugging_hist += 1
            if hugging_hist >= int(rules["hugging_min_history"]):
                flags.add("threshold_hugging")

    sim_at = _dec(rules["similarity_medium_at"])
    for item in case["context"]["receipt_similarity"]:
        if _dec(item["score"]) >= sim_at:
            flags.add("similar_receipt")

    no_inv_lines = [line for line in case["claim"]["lines"] if line["no_invoice"] and line.get("spent_date")]
    if no_inv_lines:
        current_day = max(_day(line["spent_date"]) for line in no_inv_lines)
        win_start = current_day - timedelta(days=int(rules["pattern_window_days"]))
        count = 1
        for item in history:
            if not item.get("no_invoice") or item.get("status") not in _OCCUPYING or not item.get("spent_date"):
                continue
            if win_start <= _day(item["spent_date"]) <= current_day:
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
                "amount": _dec(line["amount"]),
                "at": _moment(line.get("spent_at"), line["spent_date"]),
                "is_current": True,
            }
        )
    for item in history:
        if item.get("category") not in PER_CLAIM_CATEGORIES or item.get("status") not in _OCCUPYING:
            continue
        if int(item.get("quantity") or 1) != 1 or not item.get("spent_date") or not (item.get("merchant") or "").strip():
            continue
        events.append(
            {
                "merchant": item.get("merchant") or "",
                "category": item["category"],
                "amount": _dec(item["amount"]),
                "at": _moment(item.get("spent_at"), item["spent_date"]),
                "is_current": False,
            }
        )
    groups: dict[tuple[str, str], list[dict]] = {}
    for ev in events:
        groups.setdefault((ev["merchant"], ev["category"]), []).append(ev)
    win = timedelta(hours=int(rules["split_window_hours"]))
    min_ratio = _dec(rules["split_min_ratio"])
    min_count = int(rules["split_min_count"])
    for (_, category), group in groups.items():
        standard = standards.get(category)
        if standard is None:
            continue
        std_amount = _dec(standard)
        ordered = sorted(group, key=lambda item: item["at"])
        for idx, first in enumerate(ordered):
            cluster = [ev for ev in ordered[idx:] if ev["at"] - first["at"] <= win]
            if not any(ev["is_current"] for ev in cluster):
                continue
            amounts = [ev["amount"] for ev in cluster]
            if len(cluster) >= min_count and sum(amounts, Decimal("0")) > std_amount:
                if all(min_ratio * std_amount <= amt <= std_amount for amt in amounts):
                    flags.add("split_claim")
    return flags


def _presence_conflict(case: dict) -> bool:
    context = case["context"]
    presences: list[tuple[str, str]] = []
    for rec in context["attendance"]:
        presences.append((rec["date"], rec["city"]))
    for rec in context["travel_orders"]:
        d = _day(rec["start"])
        end = _day(rec["end"])
        while d <= end:
            presences.append((d.isoformat(), rec["city"]))
            d += timedelta(days=1)
    for rec in context["calendar"]:
        presences.append((rec["date"], rec["city"]))
    for line in case["claim"]["lines"]:
        if line.get("category") not in PRESENCE_CATEGORIES or not line.get("city") or not line.get("spent_date"):
            continue
        start = _day(line["spent_date"])
        if line["category"] == "住宿":
            days = {(start + timedelta(days=i)).isoformat() for i in range(int(line["quantity"]))}
        else:
            days = {start.isoformat()}
        for p_day, city in presences:
            if p_day in days and city != line["city"]:
                return True
    return False


def _layer3_flags(case: dict) -> set[str]:
    flags: set[str] = set()
    for line in case["claim"]["lines"]:
        item_name = (line.get("primary_voucher") or {}).get("item_name")
        if item_name in MISMATCH_ITEMS and line.get("category") in MISMATCH_CATEGORIES:
            flags.add("reason_mismatch")

    reason = case["claim"].get("reason") or ""
    matched = _CLIENT_RE.search(reason)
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
                spent = _day(line["spent_date"])
                for visit in lookup.get("visits") or []:
                    if visit.get("company") == client and abs((_day(visit["date"]) - spent).days) <= CRM_WINDOW_DAYS:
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
    flags = _layer2_flags(case, company) | _layer3_flags(case)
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
    primary_trusts: list[str] = []
    hash_bad = False
    for line in lines:
        if line["no_invoice"]:
            primary_trusts.append("L3")
        elif line.get("primary_voucher"):
            primary_trusts.append(line["primary_voucher"]["trust"])
            if line["primary_voucher"].get("hash_ok") is False:
                hash_bad = True
    total = sum((_dec(line["amount"]) for line in lines), Decimal("0"))
    threshold = _dec(company["rules"]["investigation_threshold"])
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
        "total": _fmt_money(total),
    }


__all__ = ["derive", "has_injection", "layer1_rule", "resolve_approvers"]
