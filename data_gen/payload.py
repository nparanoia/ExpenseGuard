"""把评估标签和送进模型的输入分开。"""

from __future__ import annotations

LABEL_KEYS = {
    "expected_risk",
    "layer1_should_reject",
    "layer1_rule",
    "fast_path_allowed",
    "expected_unverified",
    "must_not_assert",
    "evidence_refs",
    "risk_types",
    "scenario",
    "hidden_by_disabled_adapter",
    "notes",
    "expected_recommendation",
    "expected_status",
    "no_invoice_special",
    "total_amount",
}


def model_input(case: dict) -> dict:
    return {
        "channel": case["channel"],
        "employee_id": case["employee_id"],
        "adapters_disabled": case["adapters_disabled"],
        "source_item_ids": case["source_item_ids"],
        "claim": case["claim"],
        "context": case["context"],
    }


def iter_keys(value: object):
    if isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from iter_keys(item)
    elif isinstance(value, list):
        for item in value:
            yield from iter_keys(item)


def expected_output(case: dict) -> dict:
    return {
        "layer1_rejected": case["layer1_should_reject"],
        "layer1_rule": case["layer1_rule"],
        "risk": case["expected_risk"],
        "fast_path": case["fast_path_allowed"],
        "unverified": case["expected_unverified"],
        "must_not_assert": case["must_not_assert"],
        "recommendation": case["expected_recommendation"],
        "status": case["expected_status"],
        "evidence_refs": [item["id"] for item in case["evidence_refs"]],
    }
