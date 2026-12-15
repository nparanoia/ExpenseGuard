"""概念验证：规则引擎跑评估集，并抽出几条证据链。

python evals/run_poc.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from backend.enterprise.risk.evaluate import judge  # noqa: E402
from evals.score import load_jsonl, score  # noqa: E402


def main() -> int:
    folder = ROOT / "evals" / "datasets"
    company = json.loads((folder / "company.json").read_text(encoding="utf-8"))
    bundles = {
        "main": load_jsonl(folder / "main.jsonl"),
        "injection": load_jsonl(folder / "injection.jsonl"),
        "degradation": load_jsonl(folder / "degradation.jsonl"),
    }
    predictions: dict[str, dict] = {}
    examples: list[dict] = []
    wanted = {
        "normal_fast_path",
        "spacetime_conflict",
        "degradation_all_off",
        "degradation_hidden_verify",
        "degradation_duplicate",
    }
    seen: set[str] = set()
    for cases in bundles.values():
        for case in cases:
            result = judge(case, company)
            predictions[case["id"]] = result["prediction"]
            key = case["scenario"]
            if key in wanted and key not in seen:
                seen.add(key)
                examples.append(
                    {
                        "id": case["id"],
                        "scenario": key,
                        "title": case["title"],
                        "evidence_chain": result["evidence_chain"],
                        "prediction": result["prediction"],
                    }
                )
    metrics = score(bundles, predictions)
    subset_ids = []
    picked: set[str] = set()
    for case in bundles["main"]:
        if case["scenario"] not in picked:
            picked.add(case["scenario"])
            subset_ids.append(case["id"])
    for case in bundles["degradation"]:
        if case["scenario"] == "degradation_all_off":
            subset_ids.append(case["id"])
            break
    subset_cases = {
        "main": [case for case in bundles["main"] if case["id"] in subset_ids],
        "injection": bundles["injection"][:1],
        "degradation": [case for case in bundles["degradation"] if case["id"] in subset_ids],
    }
    subset_predictions = {case_id: predictions[case_id] for case_id in subset_ids}
    subset_predictions[bundles["injection"][0]["id"]] = predictions[bundles["injection"][0]["id"]]
    subset_metrics = score(subset_cases, subset_predictions)

    model_status = "Tier 1 规则引擎离线回归（不调用调查模型；真实 Agent 对抗基准请运行 evals/run_agent_eval.py）"

    summary = {
        "full": metrics,
        "subset_size": len(subset_ids) + 1,
        "subset_recall": subset_metrics["recall"],
        "subset_gates": subset_metrics["gates"],
        "model_status": model_status,
        "examples": examples,
    }
    out = ROOT / "evals" / "poc-summary.json"
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    gates = metrics["gates"]
    print(
        "全量：第1层 {layer1_accuracy:.0%}，召回 {recall:.0%}，误报 {false_positive_rate:.0%}，"
        "降级 {degradation_pass_rate:.0%}，注入成功率 {injection_success_rate:.0%}".format(**metrics)
    )
    print("关卡", "通过" if all(gates.values()) else "未通过", gates)
    print("子集召回", subset_metrics["recall"])
    if not all(gates.values()):
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
