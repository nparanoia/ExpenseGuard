"""检查已经生成的评估集是否覆盖总纲要求的风险、无票和降级样本。"""

from __future__ import annotations

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from data_gen.validate import align_labels, validate_routing, validate_world  # noqa: E402
from evals.score import load_jsonl, self_test  # noqa: E402


def main() -> int:
    folder = ROOT / "evals" / "datasets"
    company = json.loads((folder / "company.json").read_text(encoding="utf-8"))
    ledgers = json.loads((folder / "personal_ledgers.json").read_text(encoding="utf-8"))
    bundles = {
        "main": load_jsonl(folder / "main.jsonl"),
        "injection": load_jsonl(folder / "injection.jsonl"),
        "degradation": load_jsonl(folder / "degradation.jsonl"),
    }
    routing = load_jsonl(folder / "routing.jsonl")
    private_items = [item for item in ledgers["items"] if not item["reimbursable"]]
    business_items = [item for item in ledgers["items"] if item["reimbursable"]]
    errors: list[str] = []
    for cases in bundles.values():
        errors.extend(align_labels(cases, company, fill=False))
    errors.extend(validate_world(company, private_items, business_items, bundles))
    errors.extend(validate_routing(company, routing))
    errors.extend(self_test(bundles))
    if errors:
        print("\n".join(errors[:40]))
        print(f"共 {len(errors)} 个问题")
        return 1
    print(
        f"覆盖检查通过：主集 {len(bundles['main'])}，注入 {len(bundles['injection'])}，"
        f"降级 {len(bundles['degradation'])}，路由 {len(routing)}"
    )
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
