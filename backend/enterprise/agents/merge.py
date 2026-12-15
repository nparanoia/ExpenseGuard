"""把模型叙述合并进规则结果。确定性风险不可压低，跨城消歧必须有真实差旅/日历证据 ID 支撑。"""

from __future__ import annotations

from datetime import date, timedelta

from backend.shared.redact import redact_text

_ORDER = {"low": 0, "medium": 1, "high": 2}
_RISK_CN = {"low": "低", "medium": "中", "high": "高"}

HARD_LAYER2_FLAGS = frozenset(
    {
        "threshold_hugging",
        "similar_receipt",
        "no_invoice_high_frequency",
        "split_claim",
        "ocr_mismatch",
    }
)
HARD_LAYER3_FLAGS = frozenset({"reason_mismatch", "fake_entertainment"})
DISAMBIGUATABLE_FLAGS = frozenset({"spacetime_conflict", "no_invoice_itinerary_conflict"})
VALID_UNVERIFIED_DIMENSIONS = ("发票查验", "考勤", "差旅", "客户拜访", "日历")
PRESENCE_CATEGORIES = {"住宿", "交通"}


def higher_risk(rule_risk: str | None, model_risk: str | None) -> str | None:
    if rule_risk not in _ORDER:
        return model_risk if model_risk in _ORDER else rule_risk
    if model_risk not in _ORDER:
        return rule_risk
    if _ORDER[model_risk] > _ORDER[rule_risk]:
        return model_risk
    return rule_risk


def known_ids(case: dict) -> set[str]:
    found: set[str] = set()

    def walk(value: object) -> None:
        if isinstance(value, dict):
            item_id = value.get("id")
            if isinstance(item_id, str):
                found.add(item_id)
            for key, child in value.items():
                if key in {"similar_cases", "episodic_memory_hints"}:
                    continue
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(case.get("claim"))
    walk(case.get("context"))
    return found


def filter_unverified(rule_unverified: list[str], model_unverified: list[str]) -> list[str]:
    valid = set(VALID_UNVERIFIED_DIMENSIONS)
    merged: list[str] = []
    for item in [*rule_unverified, *model_unverified]:
        if item in valid and item not in merged:
            merged.append(item)
    return merged


def _line_days(line: dict) -> list[str]:
    start_raw = str(line.get("spent_date") or "")[:10]
    if not start_raw:
        return []
    start = date.fromisoformat(start_raw)
    if line.get("category") == "住宿":
        nights = max(int(line.get("quantity") or 1), 1)
        return [(start + timedelta(days=offset)).isoformat() for offset in range(nights)]
    return [start.isoformat()]


def _conflicting_day_cities(case: dict) -> set[tuple[str, str]]:
    context = case.get("context") or {}
    presences: list[tuple[str, str]] = []
    for record in context.get("attendance") or []:
        presences.append((str(record.get("date") or "")[:10], str(record.get("city") or "")))
    for record in context.get("travel_orders") or []:
        start = date.fromisoformat(str(record.get("start") or "")[:10])
        end = date.fromisoformat(str(record.get("end") or record.get("start") or "")[:10])
        day = start
        while day <= end:
            presences.append((day.isoformat(), str(record.get("city") or "")))
            day += timedelta(days=1)
    for record in context.get("calendar") or []:
        presences.append((str(record.get("date") or "")[:10], str(record.get("city") or "")))

    conflicts: set[tuple[str, str]] = set()
    for line in (case.get("claim") or {}).get("lines") or []:
        if line.get("category") not in PRESENCE_CATEGORIES:
            continue
        city = str(line.get("city") or "").strip()
        if not city or not line.get("spent_date"):
            continue
        for day_str in _line_days(line):
            if any(p_day == day_str and p_city != city for p_day, p_city in presences):
                conflicts.add((day_str, city))
    return conflicts


def verify_disambiguation(case: dict, rule_flags: set[str], evidence_ids: list[str]) -> list[str]:
    """核验模型给出的消歧证据 ID 是否真实存在且城市、日期覆盖所有冲突申报项。"""
    if not (rule_flags & DISAMBIGUATABLE_FLAGS):
        return []
    if rule_flags & HARD_LAYER3_FLAGS:
        return []
    wanted_ids = [str(item).strip() for item in (evidence_ids or []) if str(item).strip()]
    if not wanted_ids:
        return []

    conflicts = _conflicting_day_cities(case)
    if not conflicts:
        return []

    context = case.get("context") or {}
    candidates: list[tuple[str, str, str, str]] = []
    for rec in context.get("travel_orders") or []:
        rec_id = str(rec.get("id") or "")
        if rec_id in wanted_ids and rec.get("city") and rec.get("start"):
            start = str(rec["start"])[:10]
            end = str(rec.get("end") or start)[:10]
            candidates.append((rec_id, str(rec["city"]), start, end))
    for rec in context.get("calendar") or []:
        rec_id = str(rec.get("id") or "")
        if rec_id in wanted_ids and rec.get("city") and rec.get("date"):
            day = str(rec["date"])[:10]
            candidates.append((rec_id, str(rec["city"]), day, day))

    if not candidates:
        return []

    matched_ids: list[str] = []
    for day, city in sorted(conflicts):
        covering = [
            rec_id
            for rec_id, rec_city, start, end in candidates
            if rec_city == city and start <= day <= end
        ]
        if not covering:
            return []
        for rec_id in covering:
            if rec_id not in matched_ids:
                matched_ids.append(rec_id)
    return matched_ids


def merge_investigation(
    case: dict,
    judged: dict,
    report,
    *,
    model_label: str,
    round_num: int = 1,
    max_rounds: int = 2,
) -> dict:
    """将结构化调查结果与规则结果做确定性安全合并。"""
    merged = {
        **judged,
        "prediction": dict(judged.get("prediction") or {}),
        "evidence_chain": list(judged.get("evidence_chain") or []),
    }
    prediction = merged["prediction"]
    evidence_chain = merged["evidence_chain"]
    rule_flags = set(merged.get("flags") or [])

    allowed = known_ids(case)
    refs = [item for item in (report.evidence_refs or []) if item in allowed]
    unverified = filter_unverified(prediction.get("unverified") or [], report.unverified or [])

    verified_disambig_ids: list[str] = []
    if getattr(report, "disambiguated", False):
        verified_disambig_ids = verify_disambiguation(
            case,
            rule_flags,
            getattr(report, "disambiguation_evidence_ids", []),
        )
        if verified_disambig_ids:
            baseline = "medium" if (rule_flags & HARD_LAYER2_FLAGS) else "low"
            risk = higher_risk(baseline, report.risk)
            refs = list(dict.fromkeys([*refs, *verified_disambig_ids]))
            evidence_chain.append(
                "经调查模型结合差旅/日历证据（"
                + "、".join(verified_disambig_ids)
                + "）消歧，跨城时间线衔接合理，取消时空矛盾高风险标记。"
            )
        else:
            risk = higher_risk(prediction.get("risk"), report.risk)
            evidence_chain.append("模型尝试消歧但缺少匹配的差旅或日历证据，保留原规则风险等级。")
    else:
        prior_risk = prediction.get("risk")
        risk = higher_risk(prior_risk, report.risk)
        if risk != prior_risk and risk in _RISK_CN:
            evidence_chain.append(f"调查后风险上调为{_RISK_CN[risk]}。")

    prediction["risk"] = risk
    prediction["fast_path"] = False
    prediction["unverified"] = unverified
    prediction["evidence_refs"] = list(dict.fromkeys([*(prediction.get("evidence_refs") or []), *refs]))

    questions = list(
        dict.fromkeys(redact_text(q.strip()) for q in (report.questions or []) if q and q.strip())
    )
    if questions:
        if round_num < max_rounds:
            prediction["status"] = "need_info"
        else:
            prediction["status"] = "mgr_review"
    else:
        prediction["status"] = "mgr_review"

    if unverified:
        prediction["recommendation"] = "人工复核"
    elif prediction["status"] == "need_info":
        prediction["recommendation"] = "补充材料"
    elif questions and round_num >= max_rounds:
        prediction["recommendation"] = "人工复核"
    elif report.recommendation:
        prediction["recommendation"] = report.recommendation

    for item in case.get("tool_trace") or []:
        evidence_chain.append(f"工具 {item['tool']}：{redact_text(str(item.get('output') or ''))}")
    for finding in getattr(report, "semantic_findings", []) or []:
        text = str(finding).strip()
        if text:
            evidence_chain.append("语义核查：" + redact_text(text))
    evidence_chain.append(f"调查模型（{model_label}）：{redact_text(report.summary)}")
    if questions:
        if prediction["status"] == "need_info":
            evidence_chain.append("待员工补充：" + "；".join(questions))
        else:
            evidence_chain.append(
                f"已达最大追问轮次（{max_rounds} 轮），转经理人工复核。未决问题：" + "；".join(questions)
            )

    merged["model"] = model_label
    merged["disambiguated"] = bool(verified_disambig_ids)
    return merged
