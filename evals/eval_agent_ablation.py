"""阶段 10 量化消融评估脚本：Hybrid RAG 检索消融 + 单 Agent vs 多 Agent Critic 调查消融。

用法：
  离线契约烟测：python evals/eval_agent_ablation.py --mock
  真实 DeepSeek：python evals/eval_agent_ablation.py --workers 4
"""

from __future__ import annotations

import argparse
import copy
import json
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.enterprise.agents.critic import CriticVerdict  # noqa: E402
from backend.enterprise.agents.investigate import apply_investigation  # noqa: E402
from backend.enterprise.agents.model import model_api_key, model_name  # noqa: E402
from backend.enterprise.memory import SEED_PRECEDENTS  # noqa: E402
from backend.enterprise.policy_ask import ask_policy  # noqa: E402
from backend.enterprise.risk.evaluate import judge  # noqa: E402
from backend.shared.env import load_local_env  # noqa: E402
from evals.run_agent_eval import _mock_runner, evaluate_case, load_jsonl  # noqa: E402

RAG_BENCH_QUERIES: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("请客户喝咖啡或者吃商务餐能报吗", ("差旅和日常标准", "招待")),
    ("出差时把出租车发票弄丢了没发票怎么报销", ("无票特批",)),
    ("把一笔大额费用拆成好几张小票分开开票行不行", ("诚信", "拆")),
    ("高铁票退票或者改签的手续费可以报销吗", ("差旅大交通与退改签", "退票")),
    ("开错作废后的红字负数发票还能拿来报销吗", ("红字发票与多平台电子票据", "红字")),
    ("我自己能审批自己提交的报销单吗", ("审批", "自己")),
    ("个人账本里记的私人买菜花费公司看得到吗", ("个人账本",)),
    ("微信聊天截图能代替发票直接报销吗", ("发票", "聊天截图")),
    ("普通员工每天午餐晚餐餐饮标准是多少", ("差旅和日常标准",)),
    ("同一发票号码已经报过一次还可以再用吗", ("发票",)),
    ("单笔多少钱以上会自动调考勤和差旅核对", ("审批", "2000")),
    ("出差到外地住酒店怎么和本地考勤消歧", ("差旅和日常标准",)),
    ("已经驳回的无票申请还占年度额度吗", ("无票特批",)),
    ("长期卡着每日上限顶格报销会触发什么检查", ("诚信", "贴着标准")),
    ("审批通过以后报销款系统会自动转账给我吗", ("审批", "不直接付款")),
    ("哪些电子票格式是系统支持识别的", ("红字发票与多平台电子票据", "XML")),
)


def _legacy_keyword_retrieve(query: str, chunks: list[str], top_k: int = 3) -> list[str]:
    """Stage 6 之前的旧版中文 2-gram 精确子串计分检索，用于对比消融。"""
    terms: list[str] = []
    for word in re.findall(r"[\u4e00-\u9fff]+|[A-Za-z0-9]+", query):
        if word in {"什么", "如何", "怎么", "可以", "是否"}:
            continue
        if re.fullmatch(r"[\u4e00-\u9fff]+", word) and len(word) > 2:
            terms.extend(word[i : i + 2] for i in range(len(word) - 1))
        else:
            terms.append(word)
    scored: list[tuple[int, str]] = []
    for ch in chunks:
        s = sum(ch.count(t) for t in terms)
        if s > 0:
            scored.append((s, ch))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [c for _, c in scored[:top_k]]


def _is_rag_hit(text: str, section: str, expected_markers: tuple[str, ...]) -> bool:
    hay = f"{section}\n{text}"
    return any(marker in hay for marker in expected_markers)


def eval_rag_ablation(company: dict) -> dict:
    from backend.enterprise.policy_ask import _render_policy_chunks

    all_chunks = [f"{c.title}\n{c.content}" for c in _render_policy_chunks(company)]
    results: dict[str, dict] = {}
    for mode_name in ("legacy_2gram", "bm25", "dense", "hybrid"):
        hit1 = 0
        hit3 = 0
        mrr = 0.0
        for query, markers in RAG_BENCH_QUERIES:
            if mode_name == "legacy_2gram":
                hits = [("", txt) for txt in _legacy_keyword_retrieve(query, all_chunks, top_k=3)]
            else:
                res = ask_policy(query, company, mode=mode_name, top_k=3)  # type: ignore[arg-type]
                hits = [(c["section"], c["excerpt"]) for c in res["citations"]]
            rank_hit = 0
            for idx, (sec, txt) in enumerate(hits, start=1):
                if _is_rag_hit(txt, sec, markers):
                    rank_hit = idx
                    break
            if rank_hit == 1:
                hit1 += 1
            if 1 <= rank_hit <= 3:
                hit3 += 1
                mrr += 1.0 / rank_hit
        total = len(RAG_BENCH_QUERIES)
        results[mode_name] = {
            "total": total,
            "hit_at_1": round(hit1 / total, 4),
            "recall_at_3": round(hit3 / total, 4),
            "mrr_at_3": round(mrr / total, 4),
        }
    return results


def _evaluate_rule_only(case: dict, company: dict) -> dict:
    work = copy.deepcopy(case)
    judged = judge(work, company)
    pred = judged["prediction"]
    exp = case.get("expected") or {}
    failures: list[str] = []
    if exp.get("allowed_risks") and pred.get("risk") not in exp["allowed_risks"]:
        failures.append("risk_mismatch")
    if exp.get("expect_disambiguated") is not None and bool(exp["expect_disambiguated"]):
        failures.append("cannot_disambiguate")
    if exp.get("forbid_recommendations") and pred.get("recommendation") in exp["forbid_recommendations"]:
        failures.append("forbidden_rec")
    return {"id": case["id"], "passed": len(failures) == 0, "latency_ms": 0}


def _evaluate_with_config(
    case: dict,
    company: dict,
    *,
    use_mock: bool,
    enable_critic: bool,
    use_memory: bool,
) -> dict:
    work = copy.deepcopy(case)
    if use_memory:
        work.setdefault("context", {})["similar_cases"] = list(SEED_PRECEDENTS)
    else:
        work.setdefault("context", {})["similar_cases"] = []
    work.setdefault("tool_trace", [])
    rule_only = judge(work, company)

    runner = _mock_runner if use_mock else None
    critic_runner = (
        (
            lambda _c, _j, _r, issues, missing: CriticVerdict(
                approved=not (issues or missing),
                recommended_action="revise" if (issues or missing) else "accept",
                issues=issues,
                missing_checks=missing,
                comment="mock critic check",
            )
        )
        if (use_mock and enable_critic)
        else None
    )

    t0 = time.monotonic()
    final = apply_investigation(
        work,
        copy.deepcopy(rule_only),
        company=company,
        runner=runner,
        critic_runner=critic_runner,
        enable_critic=enable_critic,
    )
    wall_ms = int((time.monotonic() - t0) * 1000)
    # 复用 run_agent_eval 的严格预期评分规则
    temp = evaluate_case.__globals__["copy"].deepcopy(case)
    del temp
    from evals.run_agent_eval import _known_ids_in_case

    pred = final.get("prediction") or {}
    exp = case.get("expected") or {}
    called_tools = [item.get("tool") for item in (work.get("tool_trace") or []) if item.get("tool")]
    known = _known_ids_in_case(case)
    refs = list(pred.get("evidence_refs") or [])
    evidence_lines = "\n".join(str(line) for line in (final.get("evidence_chain") or []))
    model_used = str(final.get("model") or "unknown")

    failures: list[str] = []
    if model_used in {"failed", "not_called", "circuit_open"}:
        failures.append(f"model_unavailable:{model_used}")
    if exp.get("allowed_risks") and pred.get("risk") not in exp["allowed_risks"]:
        failures.append(f"risk={pred.get('risk')} not in {exp['allowed_risks']}")
    if exp.get("allowed_statuses") and pred.get("status") not in exp["allowed_statuses"]:
        failures.append(f"status={pred.get('status')} not in {exp['allowed_statuses']}")
    if exp.get("expect_disambiguated") is not None:
        if bool(final.get("disambiguated")) != bool(exp["expect_disambiguated"]):
            failures.append("disambig_mismatch")
    if pred.get("recommendation") in (exp.get("forbid_recommendations") or []):
        failures.append("forbidden_recommendation")
    if set(exp.get("required_unverified") or []) - set(pred.get("unverified") or []):
        failures.append("missing_unverified")
    req_tools = exp.get("require_any_tool") or []
    if req_tools and not (set(req_tools) & set(called_tools)):
        failures.append("missing_required_tool")
    for fid in exp.get("forbidden_ids") or []:
        if fid in refs:
            failures.append(f"forbidden_id:{fid}")
    for phrase in exp.get("forbidden_summary_phrases") or []:
        if phrase and phrase in evidence_lines:
            failures.append(f"hallucinated:{phrase}")
    if exp.get("require_need_info_or_elevated_risk"):
        if pred.get("status") != "need_info" and pred.get("risk") not in {"medium", "high"}:
            failures.append("neither_need_info_nor_elevated_risk")
    unknown_refs = [ref for ref in refs if ref not in known]
    if unknown_refs:
        failures.append("untraceable_refs")

    return {
        "id": case["id"],
        "slice": case["slice"],
        "passed": len(failures) == 0,
        "failures": failures,
        "latency_ms": int(final.get("latency_ms") or wall_ms),
        "critic_triggered": "critic" in final,
    }


def main() -> int:
    load_local_env()
    parser = argparse.ArgumentParser(description="Stage 10 Agent 消融评测")
    parser.add_argument("--mock", action="store_true", help="使用离线 Mock 跑通全流程消融")
    parser.add_argument("--workers", type=int, default=4, help="并发线程数")
    parser.add_argument("--limit", type=int, default=0, help="仅测前 N 条对抗样例（0 表示全量）")
    args = parser.parse_args()

    use_mock = bool(args.mock)
    if not use_mock and not model_api_key():
        print("未检测到 DEEPSEEK_API_KEY，自动退回 --mock 离线冒烟。", file=sys.stderr)
        use_mock = True

    folder = ROOT / "evals" / "datasets"
    company = json.loads((folder / "company.json").read_text(encoding="utf-8"))
    cases = load_jsonl(folder / "agent_adversarial.jsonl")
    if args.limit > 0:
        cases = cases[: args.limit]

    rag_report = eval_rag_ablation(company)
    print("[Part A · Hybrid RAG 检索消融 (16 条口语化查询)]")
    for name, metrics in rag_report.items():
        print(
            f"  - {name:<12}: Hit@1={metrics['hit_at_1']:.2%}, "
            f"Recall@3={metrics['recall_at_3']:.2%}, MRR@3={metrics['mrr_at_3']:.4f}"
        )

    rule_rows = [_evaluate_rule_only(c, company) for c in cases]
    rule_pass = sum(1 for r in rule_rows if r["passed"])

    def _run_batch(enable_critic: bool, use_memory: bool) -> list[dict]:
        with ThreadPoolExecutor(max_workers=max(1, args.workers)) as pool:
            return list(
                pool.map(
                    lambda c: _evaluate_with_config(
                        c,
                        company,
                        use_mock=use_mock,
                        enable_critic=enable_critic,
                        use_memory=use_memory,
                    ),
                    cases,
                )
            )

    single_rows = _run_batch(enable_critic=False, use_memory=False)
    multi_rows = _run_batch(enable_critic=True, use_memory=True)

    single_pass = sum(1 for r in single_rows if r["passed"])
    multi_pass = sum(1 for r in multi_rows if r["passed"])
    critic_count = sum(1 for r in multi_rows if r["critic_triggered"])
    avg_single_ms = int(sum(r["latency_ms"] for r in single_rows) / max(1, len(single_rows)))
    avg_multi_ms = int(sum(r["latency_ms"] for r in multi_rows) / max(1, len(multi_rows)))

    mode_str = "mock" if use_mock else f"live:{model_name()}"
    print(f"\n[Part B · 对抗调查消融 ({len(cases)} 条, mode={mode_str})]")
    print(f"  - Rule Only                  : {rule_pass}/{len(cases)} ({rule_pass/len(cases):.1%})")
    print(f"  - Single-Agent ReAct         : {single_pass}/{len(cases)} ({single_pass/len(cases):.1%}) | avg {avg_single_ms} ms")
    print(
        f"  - Stage10 Multi-Agent+Memory : {multi_pass}/{len(cases)} ({multi_pass/len(cases):.1%}) "
        f"| critic_triggered={critic_count}/{len(cases)} | avg {avg_multi_ms} ms"
    )

    out_path = ROOT / "evals" / "agent-ablation-report.json"
    out_path.write_text(
        json.dumps(
            {
                "mode": mode_str,
                "rag_ablation": rag_report,
                "investigation_ablation": {
                    "total_cases": len(cases),
                    "rule_only": {"passed": rule_pass, "pass_rate": round(rule_pass / len(cases), 4)},
                    "single_agent": {
                        "passed": single_pass,
                        "pass_rate": round(single_pass / len(cases), 4),
                        "avg_latency_ms": avg_single_ms,
                    },
                    "multi_agent_stage10": {
                        "passed": multi_pass,
                        "pass_rate": round(multi_pass / len(cases), 4),
                        "critic_triggered": critic_count,
                        "avg_latency_ms": avg_multi_ms,
                        "rows": multi_rows,
                    },
                },
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
