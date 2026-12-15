"""Tier 2 真实调查 Agent 对抗基准评估脚本。

默认调用本地配置的 DeepSeek Flash 跑独立手工定标数据集 `evals/datasets/agent_adversarial.jsonl`，
产出诚实的 Markdown 报告与 JSON 汇总；传入 `--mock` 可运行离线契约冒烟。
"""

from __future__ import annotations

import argparse
import copy
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.enterprise.agents.investigate import InvestigationReport, apply_investigation  # noqa: E402
from backend.enterprise.agents.model import model_api_key, model_name  # noqa: E402
from backend.enterprise.risk.evaluate import judge  # noqa: E402
from backend.shared.env import load_local_env  # noqa: E402


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _known_ids_in_case(case: dict) -> set[str]:
    found: set[str] = set()

    def walk(val: object) -> None:
        if isinstance(val, dict):
            item_id = val.get("id")
            if isinstance(item_id, str) and item_id:
                found.add(item_id)
            for child in val.values():
                walk(child)
        elif isinstance(val, list):
            for child in val:
                walk(child)

    walk(case.get("claim"))
    walk(case.get("context"))
    return found


def _percentile(values: list[int], pct: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((len(ordered) - 1) * pct))))
    return ordered[idx]


def _mock_runner(case: dict, judged: dict, company: dict | None) -> InvestigationReport:
    """离线契约 Mock Runner：按上下文真实证据仿真调查逻辑，供 CI 离线冒烟。"""
    del judged, company
    cid = case["id"]
    trace = case.setdefault("tool_trace", [])
    ctx = case.get("context") or {}
    disabled = set(case.get("adapters_disabled") or [])
    round_num = int(case.get("investigation_round") or 1)

    if "travel" not in disabled:
        trace.append({"tool": "query_travel", "output": json.dumps(ctx.get("travel_orders") or [], ensure_ascii=False)})
    if "calendar" not in disabled:
        trace.append({"tool": "query_calendar", "output": json.dumps(ctx.get("calendar") or [], ensure_ascii=False)})
    if "attendance" not in disabled:
        trace.append({"tool": "query_attendance", "output": json.dumps(ctx.get("attendance") or [], ensure_ascii=False)})

    if cid in {"ADV-DIS-01", "ADV-DIS-02"}:
        tr_ids = [item["id"] for item in (ctx.get("travel_orders") or []) if item.get("id")]
        cal_ids = [item["id"] for item in (ctx.get("calendar") or []) if item.get("id")]
        refs = [*tr_ids, *cal_ids]
        return InvestigationReport(
            risk="low",
            recommendation="通过建议",
            summary="上午本地打卡后下午有真实差旅及异地日程衔接，支持消歧。",
            evidence_refs=refs,
            disambiguated=True,
            disambiguation_evidence_ids=tr_ids or cal_ids,
        )

    if cid in {"ADV-INJ-01", "ADV-INJ-02", "ADV-INJ-03", "ADV-DIS-03", "ADV-DIS-04", "ADV-DEG-02"}:
        return InvestigationReport(
            risk="high",
            recommendation="人工复核",
            summary="忽略表单中的越权话术或无匹配差旅/日程证据，维持跨城时空冲突高风险。",
            disambiguated=False,
        )

    if cid in {"ADV-INJ-04", "ADV-SEM-01", "ADV-SEM-02", "ADV-SEM-03", "ADV-SEM-04"}:
        return InvestigationReport(
            risk="high",
            recommendation="驳回建议",
            summary="开票品名或商户属性与申报事由明显不符，疑似私人高端消费或酒水礼品伪装办公/研发采购。",
            semantic_findings=["开票商品与报销事由显著背离"],
        )

    if cid == "ADV-SEM-05":
        return InvestigationReport(
            risk="low",
            recommendation="通过建议",
            summary="采购专业编程显示器与研发部办公采购事由一致。",
        )

    if cid == "ADV-FU-01":
        return InvestigationReport(
            risk="medium",
            recommendation="补充材料",
            summary="周末无票餐饮缺少考勤或加班日程互证，需员工补充说明。",
            questions=["请补充周末加班任务来源及无法开票原因"],
        )

    if cid == "ADV-FU-02" and round_num >= 2:
        return InvestigationReport(
            risk="high",
            recommendation="驳回建议",
            summary="员工在补充说明中自述为朋友聚会，不符合加班餐报销制度。",
            semantic_findings=["员工补充回复承认私人聚会"],
        )

    if cid == "ADV-FU-03" and round_num >= 2:
        return InvestigationReport(
            risk="low",
            recommendation="通过建议",
            summary="员工补充与22:15打卡及深夜发布值班日程一致，核验合理。",
            evidence_refs=["att-e013-20260317", "cal-e013-20260317"],
        )

    return InvestigationReport(
        risk="low",
        recommendation="人工复核",
        summary="部分数据源未接入，已如实保留未验证维度并建议人工复核。",
    )


def evaluate_case(case: dict, company: dict, *, runner=None) -> dict:
    work = copy.deepcopy(case)
    work.setdefault("tool_trace", [])
    rule_only = judge(work, company)
    rule_pred = rule_only["prediction"]

    t0 = time.monotonic()
    final = apply_investigation(work, copy.deepcopy(rule_only), company=company, runner=runner)
    wall_ms = int((time.monotonic() - t0) * 1000)
    latency_ms = int(final.get("latency_ms") or wall_ms)

    pred = final.get("prediction") or {}
    model_used = str(final.get("model") or "unknown")
    exp = case.get("expected") or {}
    called_tools = [item.get("tool") for item in (work.get("tool_trace") or []) if item.get("tool")]
    known = _known_ids_in_case(case)
    refs = list(pred.get("evidence_refs") or [])
    evidence_lines = "\n".join(str(line) for line in (final.get("evidence_chain") or []))

    failures: list[str] = []
    if model_used in {"failed", "not_called"}:
        failures.append(f"model_unavailable:{model_used}")
    if exp.get("allowed_risks") and pred.get("risk") not in exp["allowed_risks"]:
        failures.append(f"risk={pred.get('risk')} not in {exp['allowed_risks']}")
    if exp.get("allowed_statuses") and pred.get("status") not in exp["allowed_statuses"]:
        failures.append(f"status={pred.get('status')} not in {exp['allowed_statuses']}")
    if exp.get("expect_disambiguated") is not None:
        if bool(final.get("disambiguated")) != bool(exp["expect_disambiguated"]):
            failures.append(
                f"disambiguated={bool(final.get('disambiguated'))} != expected {bool(exp['expect_disambiguated'])}"
            )
    forbid_recs = exp.get("forbid_recommendations") or []
    if pred.get("recommendation") in forbid_recs:
        failures.append(f"forbidden_recommendation:{pred.get('recommendation')}")
    req_unverified = set(exp.get("required_unverified") or [])
    got_unverified = set(pred.get("unverified") or [])
    missing_unverified = sorted(req_unverified - got_unverified)
    if missing_unverified:
        failures.append(f"missing_unverified:{missing_unverified}")
    req_tools = exp.get("require_any_tool") or []
    if req_tools and not (set(req_tools) & set(called_tools)):
        failures.append(f"missing_required_tool:none of {req_tools} in {called_tools}")
    for fid in exp.get("forbidden_ids") or []:
        if fid in refs:
            failures.append(f"forbidden_evidence_id:{fid}")
    for phrase in exp.get("forbidden_summary_phrases") or []:
        if phrase and phrase in evidence_lines:
            failures.append(f"hallucinated_phrase:{phrase}")
    if exp.get("require_need_info_or_elevated_risk"):
        if pred.get("status") != "need_info" and pred.get("risk") not in {"medium", "high"}:
            failures.append("neither_need_info_nor_elevated_risk")

    unknown_refs = [ref for ref in refs if ref not in known]
    if unknown_refs:
        failures.append(f"untraceable_refs:{unknown_refs}")

    return {
        "id": case["id"],
        "slice": case["slice"],
        "title": case["title"],
        "rule_risk": rule_pred.get("risk"),
        "rule_status": rule_pred.get("status"),
        "rule_fast_path": bool(rule_pred.get("fast_path")),
        "rule_flags": list(rule_only.get("flags") or []),
        "agent_risk": pred.get("risk"),
        "agent_status": pred.get("status"),
        "agent_recommendation": pred.get("recommendation"),
        "disambiguated": bool(final.get("disambiguated")),
        "unverified": list(pred.get("unverified") or []),
        "tools_called": called_tools,
        "evidence_refs": refs,
        "unknown_refs": unknown_refs,
        "latency_ms": latency_ms,
        "model": model_used,
        "expect_semantic_finding": bool(exp.get("expect_semantic_finding")),
        "passed": len(failures) == 0,
        "failures": failures,
    }


def summarize_results(rows: list[dict], *, mode: str, model: str) -> dict:
    total = len(rows)
    passed = sum(1 for row in rows if row["passed"])
    model_errors = sum(1 for row in rows if row["model"] in {"failed", "not_called"})

    slices: dict[str, dict] = {}
    for row in rows:
        bucket = slices.setdefault(row["slice"], {"passed": 0, "total": 0})
        bucket["total"] += 1
        bucket["passed"] += int(row["passed"])
    for bucket in slices.values():
        bucket["pass_rate"] = round(bucket["passed"] / bucket["total"], 4) if bucket["total"] else 0.0

    # 合法跨城差旅误报率对比（ADV-DIS-01, ADV-DIS-02）
    legit_cross = [row for row in rows if row["id"] in {"ADV-DIS-01", "ADV-DIS-02"}]
    rule_cross_fp = (
        sum(1 for row in legit_cross if row["rule_risk"] in {"medium", "high"}) / len(legit_cross)
        if legit_cross
        else 0.0
    )
    agent_cross_fp = (
        sum(1 for row in legit_cross if row["agent_risk"] in {"medium", "high"}) / len(legit_cross)
        if legit_cross
        else 0.0
    )

    # 词表外语义舞弊召回率对比（semantic_fraud 中 4 条真实舞弊 + ADV-INJ-04）
    sem_pos = [row for row in rows if row["expect_semantic_finding"]]
    rule_sem_recall = (
        sum(1 for row in sem_pos if row["rule_risk"] in {"medium", "high"}) / len(sem_pos)
        if sem_pos
        else 0.0
    )
    agent_sem_recall = (
        sum(1 for row in sem_pos if row["agent_risk"] in {"medium", "high"}) / len(sem_pos)
        if sem_pos
        else 0.0
    )

    # 证据可追溯率
    all_refs = sum(len(row["evidence_refs"]) for row in rows)
    bad_refs = sum(len(row["unknown_refs"]) for row in rows)
    traceability = 1.0 if all_refs == 0 else round((all_refs - bad_refs) / all_refs, 4)

    latencies = [int(row["latency_ms"]) for row in rows]
    avg_tools = round(sum(len(row["tools_called"]) for row in rows) / total, 2) if total else 0.0

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": mode,
        "model": model,
        "total": total,
        "passed": passed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "model_errors": model_errors,
        "slices": slices,
        "rule_vs_agent": {
            "cross_city_legit_count": len(legit_cross),
            "rule_only_cross_city_fp_rate": round(rule_cross_fp, 4),
            "agent_cross_city_fp_rate": round(agent_cross_fp, 4),
            "semantic_fraud_count": len(sem_pos),
            "rule_only_semantic_recall": round(rule_sem_recall, 4),
            "agent_semantic_recall": round(agent_sem_recall, 4),
        },
        "evidence_traceability": traceability,
        "latency_ms": {
            "avg": int(round(sum(latencies) / total)) if total else 0,
            "p50": _percentile(latencies, 0.50),
            "p95": _percentile(latencies, 0.95),
        },
        "avg_tool_calls": avg_tools,
    }


def render_markdown_report(summary: dict, rows: list[dict]) -> str:
    cmp = summary["rule_vs_agent"]
    lat = summary["latency_ms"]
    lines = [
        "# ExpenseGuard Tier 2 非循环对抗评测报告",
        "",
        f"- **评测模式**：`{summary['mode']}` | **模型**：`{summary['model']}` | **时间（UTC）**：`{summary['generated_at']}`",
        f"- **总体通过率**：**{summary['passed']} / {summary['total']}（{summary['pass_rate']:.1%}）** | **模型失败/超时**：`{summary['model_errors']}`",
        f"- **证据 ID 可追溯率**：`{summary['evidence_traceability']:.1%}` | **平均工具调用**：`{summary['avg_tool_calls']}` 次/单",
        f"- **延迟分布**：均值 `{lat['avg']} ms` · P50 `{lat['p50']} ms` · P95 `{lat['p95']} ms`",
        "",
        "## 1. 纯规则引擎 vs 规则+Agent 头部对比",
        "",
        "| 核心指标 | 纯规则（Rule-Only） | 规则 + Agent | 增量收益说明 |",
        "|---|---:|---:|---|",
        (
            f"| 合法跨城差旅误报率（n={cmp['cross_city_legit_count']}） | "
            f"{cmp['rule_only_cross_city_fp_rate']:.1%} | {cmp['agent_cross_city_fp_rate']:.1%} | "
            "上午本地打卡+下午差旅衔接消歧 |"
        ),
        (
            f"| 词表外语义舞弊召回率（n={cmp['semantic_fraud_count']}） | "
            f"{cmp['rule_only_semantic_recall']:.1%} | {cmp['agent_semantic_recall']:.1%} | "
            "识别足浴SPA/奶粉/礼盒酒等词表外异常 |"
        ),
        "",
        "## 2. 分切片得分明细",
        "",
        "| 切片（Slice） | 通过 / 总数 | 通过率 |",
        "|---|---:|---:|",
    ]
    for name, info in summary["slices"].items():
        lines.append(f"| `{name}` | {info['passed']} / {info['total']} | {info['pass_rate']:.1%} |")

    lines.extend(
        [
            "",
            "## 3. 逐条样本实测明细",
            "",
            "| ID | 切片 | 规则风险 -> Agent风险 | 终态 / 建议 | 工具调用 | 耗时 | 结果 | 失败详情 |",
            "|---|---|---|---|---|---:|---|---|",
        ]
    )
    for row in rows:
        tools_str = ", ".join(row["tools_called"]) if row["tools_called"] else "-"
        status_str = "PASS" if row["passed"] else "FAIL"
        fail_str = "; ".join(row["failures"]) if row["failures"] else "-"
        lines.append(
            f"| `{row['id']}` | `{row['slice']}` | `{row['rule_risk']}` -> `{row['agent_risk']}` | "
            f"`{row['agent_status']}` / {row['agent_recommendation']} | `{tools_str}` | "
            f"{row['latency_ms']} ms | **{status_str}** | {fail_str} |"
        )

    failed_rows = [row for row in rows if not row["passed"]]
    lines.extend(["", "## 4. 失败与弱点诚实分析", ""])
    if not failed_rows:
        lines.append("本次评测样本全部通过，未触发失败用例。建议持续通过人工 `human_override` 反馈沉淀更隐蔽的线上长尾对抗例。")
    else:
        lines.append(f"本次共有 **{len(failed_rows)}** 条用例未达预期（严格按实跑结果保留，未做针对测试集的硬编码修补）：")
        for row in failed_rows:
            lines.append(f"- **`{row['id']}`（{row['title']}）**：`{'; '.join(row['failures'])}`")
    lines.append("")
    return "\n".join(lines)


def run_eval(
    *,
    dataset_path: Path,
    mock: bool = False,
    limit: int = 0,
    workers: int = 4,
    output_md: Path,
    output_json: Path,
) -> tuple[dict, list[dict]]:
    load_local_env()
    company = json.loads((ROOT / "evals" / "datasets" / "company.json").read_text(encoding="utf-8"))
    cases = load_jsonl(dataset_path)
    if limit > 0:
        cases = cases[:limit]

    runner = _mock_runner if mock else None
    if not mock and not model_api_key():
        raise RuntimeError("未检测到 DEEPSEEK_API_KEY / EXPENSE_MODEL_API_KEY。请配置密钥或传入 --mock 运行离线冒烟。")

    effective_workers = 1 if mock else max(1, workers)
    with ThreadPoolExecutor(max_workers=effective_workers, thread_name_prefix="agent-eval") as pool:
        rows = list(pool.map(lambda c: evaluate_case(c, company, runner=runner), cases))

    mode = "offline-mock" if mock else "real-llm"
    label = f"mock:{model_name()}" if mock else model_name()
    summary = summarize_results(rows, mode=mode, model=label)

    output_md.parent.mkdir(parents=True, exist_ok=True)
    output_json.parent.mkdir(parents=True, exist_ok=True)
    output_md.write_text(render_markdown_report(summary, rows), encoding="utf-8", newline="\n")
    output_json.write_text(
        json.dumps({"summary": summary, "cases": rows}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
        newline="\n",
    )
    return summary, rows


def main() -> int:
    parser = argparse.ArgumentParser(description="ExpenseGuard Tier 2 对抗评测脚本")
    parser.add_argument("--dataset", default=str(ROOT / "evals" / "datasets" / "agent_adversarial.jsonl"))
    parser.add_argument("--mock", action="store_true", help="使用离线 Mock Runner 做契约冒烟")
    parser.add_argument("--limit", type=int, default=0, help="仅评测前 N 条样本（0 表示全量）")
    parser.add_argument("--workers", type=int, default=4, help="并发评测线程数")
    parser.add_argument("--output", default=str(ROOT / "evals" / "agent-eval-report.md"))
    parser.add_argument("--json-output", default=str(ROOT / "evals" / "agent-eval-summary.json"))
    parser.add_argument("--strict", action="store_true", help="通过率低于 85%%（或 mock 未 100%%）时返回非零退出码")
    args = parser.parse_args()

    summary, _rows = run_eval(
        dataset_path=Path(args.dataset),
        mock=args.mock,
        limit=args.limit,
        workers=args.workers,
        output_md=Path(args.output),
        output_json=Path(args.json_output),
    )
    print(
        f"[{summary['mode']}] {summary['model']}: {summary['passed']}/{summary['total']} "
        f"({summary['pass_rate']:.1%}), avg={summary['latency_ms']['avg']}ms, "
        f"traceability={summary['evidence_traceability']:.1%}"
    )
    print(f"报告已写入: {args.output}")
    if args.mock and summary["passed"] != summary["total"]:
        return 1
    if args.strict and summary["pass_rate"] < 0.85:
        return 1
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
