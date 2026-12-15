"""模型只能上调风险，不能打开快速通道。"""

from backend.enterprise.agents.merge import higher_risk, known_ids


def test_model_cannot_lower_risk():
    assert higher_risk("high", "low") == "high"
    assert higher_risk("medium", "low") == "medium"
    assert higher_risk("low", "high") == "high"
    assert higher_risk("low", "not-a-level") == "low"


def test_unknown_evidence_ids_are_visible_for_filtering():
    case = {"claim": {"lines": [{"primary_voucher": {"id": "v-1"}}]}, "context": {"attendance": [{"id": "att-1"}]}}
    assert known_ids(case) == {"v-1", "att-1"}
