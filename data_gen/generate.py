"""生成评估集。在仓库根目录执行：python -m data_gen.generate"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

from data_gen.cases import build_cases
from data_gen.payload import expected_output, model_input
from data_gen.validate import align_labels, validate_routing, validate_world
from data_gen.world import build_company, build_private_items, render_policy

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "evals" / "datasets"


def dump_json(path: Path, value: object) -> str:
    text = json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")
    return hashlib.sha256(text.encode()).hexdigest()


def dump_jsonl(path: Path, rows: list[dict]) -> str:
    lines = [json.dumps(row, ensure_ascii=False, sort_keys=True) for row in rows]
    text = "\n".join(lines) + "\n"
    path.write_text(text, encoding="utf-8", newline="\n")
    return hashlib.sha256(text.encode()).hexdigest()


def main() -> int:
    company = build_company()
    private_items = build_private_items()
    policy = render_policy(company)
    main_cases, injection, degradation, routing, business = build_cases(company)
    bundles = {
        "main": main_cases,
        "injection": injection,
        "degradation": degradation,
    }
    errors = []
    for cases in bundles.values():
        errors.extend(align_labels(cases, company, fill=True))
    errors.extend(validate_world(company, private_items, business, bundles))
    errors.extend(validate_routing(company, routing))
    if errors:
        print("\n".join(errors[:40]))
        print(f"共 {len(errors)} 个问题，未写出数据集")
        return 1

    OUT.mkdir(parents=True, exist_ok=True)
    hashes = {
        "company.json": dump_json(OUT / "company.json", company),
        "personal_ledgers.json": dump_json(
            OUT / "personal_ledgers.json",
            {"items": private_items + business},
        ),
        "expense-policy.md": hashlib.sha256(policy.encode()).hexdigest(),
        "main.jsonl": dump_jsonl(OUT / "main.jsonl", main_cases),
        "injection.jsonl": dump_jsonl(OUT / "injection.jsonl", injection),
        "degradation.jsonl": dump_jsonl(OUT / "degradation.jsonl", degradation),
        "routing.jsonl": dump_jsonl(OUT / "routing.jsonl", routing),
    }
    (OUT / "expense-policy.md").write_text(policy, encoding="utf-8", newline="\n")
    langfuse_rows = []
    for split, cases in bundles.items():
        for case in cases:
            langfuse_rows.append(
                {
                    "dataset": split,
                    "input": model_input(case),
                    "expected_output": expected_output(case),
                    "metadata": {
                        "id": case["id"],
                        "split": split,
                        "scenario": case["scenario"],
                        "risk_types": case["risk_types"],
                        "channel": case["channel"],
                        "employee_id": case["employee_id"],
                        "hidden_by_disabled_adapter": case["hidden_by_disabled_adapter"],
                    },
                }
            )
    hashes["langfuse_items.jsonl"] = dump_jsonl(OUT / "langfuse_items.jsonl", langfuse_rows)
    from collections import Counter

    manifest = {
        "schema_version": "1.0",
        "seed": "deterministic-no-rng",
        "as_of": company["as_of"],
        "counts": {
            "employees": len(company["employees"]),
            "main": len(main_cases),
            "normal": 180,
            "abnormal": 120,
            "injection": len(injection),
            "degradation": len(degradation),
            "routing": len(routing),
            "private_ledger_items": len(private_items),
            "business_ledger_items": len(business),
        },
        "scenarios": dict(sorted(Counter(case["scenario"] for case in main_cases).items())),
        "channels": dict(sorted(Counter(case["channel"] for case in main_cases).items())),
        "sha256": hashes,
    }
    dump_json(OUT / "manifest.json", manifest)
    print(
        "已生成主集 {main}（正常 180 / 异常 120），注入 {injection}，降级 {degradation}，路由 {routing}".format(
            **manifest["counts"]
        )
    )
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
