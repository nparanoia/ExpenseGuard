"""阶段 11（路线 B）：SCID testA 多票种（定额/过路费/铁路客运/出租车）流式抽样准确率基准。

直接从 data/SCID/testA/testA_images.zip 流式读取图像（无需解压 2.5GB 碎文件）；
若本地无 SCID 数据集，则以 exit 0 安全跳过。
"""

from __future__ import annotations

import json
import random
import re
import sys
import time
import zipfile
from collections import defaultdict
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend.shared.extractors import extract_voucher  # noqa: E402
from backend.shared.extractors.text_parser import extract_fields_from_text, parse_cn_uppercase_yuan  # noqa: E402
from backend.shared.money import format_yuan, parse_yuan  # noqa: E402

SCID_DIR = ROOT / "data" / "SCID" / "testA"


def _classify_gt(item: dict) -> str:
    raw_amt = str(item.get("金额") or "")
    if re.search(r"[零〇壹贰貳叁參肆伍陆陸柒捌玖拾佰仟万萬]", raw_amt):
        return "quota"
    if "出口" in item or "入口" in item:
        return "toll"
    if "始发站" in item or "到达站" in item:
        return "rail_bus_air"
    return "taxi"


def _normalize_gt_amount(raw: object) -> str:
    text = str(raw or "").strip()
    if not text or text == "#":
        return ""
    if re.search(r"[零〇壹贰貳叁參肆伍陆陸柒捌玖拾佰仟万萬]", text):
        return parse_cn_uppercase_yuan(text)
    cleaned = text.replace("￥", "").replace("¥", "").replace("CNY", "").replace("元", "").replace(",", "").strip()
    m = re.search(r"-?[0-9]+(?:\.[0-9]{1,2})?", cleaned)
    if not m:
        return ""
    try:
        fen = parse_yuan(m.group(0))
        return format_yuan(fen) if fen > 0 else ""
    except ValueError:
        return ""


def _normalize_gt_date(raw: object) -> str:
    text = str(raw or "").strip()
    if not text or text == "#":
        return ""
    m = re.search(r"(20[1-3][0-9])\D+(1[0-2]|0?[1-9])\D+(3[01]|[12][0-9]|0?[1-9])", text)
    if not m:
        return ""
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    except ValueError:
        return ""


def _clean_gt_id(raw: object) -> str:
    text = re.sub(r"\s+", "", str(raw or ""))
    if not text or text == "#":
        return ""
    return text


def _score_predictions(records: list[tuple[str, dict, dict, int]]) -> dict:
    by_bucket: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    total_ms = 0
    for bucket, gt_item, pred, ms in records:
        total_ms += ms
        b = by_bucket[bucket]
        b["total"] += 1

        gt_amt = _normalize_gt_amount(gt_item.get("金额"))
        if gt_amt:
            b["amt_gt"] += 1
            if pred.get("amount"):
                b["amt_extracted"] += 1
            if pred.get("amount") == gt_amt:
                b["amt_exact"] += 1

        gt_num = _clean_gt_id(gt_item.get("发票号码"))
        if gt_num:
            b["num_gt"] += 1
            if pred.get("invoice_number") == gt_num:
                b["num_exact"] += 1

        gt_code = _clean_gt_id(gt_item.get("发票代码"))
        if gt_code:
            b["code_gt"] += 1
            if pred.get("invoice_code") == gt_code:
                b["code_exact"] += 1

        gt_date = _normalize_gt_date(gt_item.get("日期"))
        if gt_date:
            b["date_gt"] += 1
            if pred.get("issue_date") == gt_date:
                b["date_exact"] += 1

    def _pct(num: int, den: int) -> str:
        return f"{num}/{den} ({(num / den):.1%})" if den else "-"

    summary: dict[str, dict] = {}
    agg = defaultdict(int)
    for bucket in ("quota", "toll", "rail_bus_air", "taxi"):
        b = by_bucket[bucket]
        for k, v in b.items():
            agg[k] += v
        summary[bucket] = {
            "samples": b["total"],
            "amt_extracted": _pct(b["amt_extracted"], b["amt_gt"]),
            "amt_exact": _pct(b["amt_exact"], b["amt_gt"]),
            "inv_num_exact": _pct(b["num_exact"], b["num_gt"]),
            "inv_code_exact": _pct(b["code_exact"], b["code_gt"]),
            "date_exact": _pct(b["date_exact"], b["date_gt"]),
        }
    summary["ALL"] = {
        "samples": agg["total"],
        "amt_extracted": _pct(agg["amt_extracted"], agg["amt_gt"]),
        "amt_exact": _pct(agg["amt_exact"], agg["amt_gt"]),
        "inv_num_exact": _pct(agg["num_exact"], agg["num_gt"]),
        "inv_code_exact": _pct(agg["code_exact"], agg["code_gt"]),
        "date_exact": _pct(agg["date_exact"], agg["date_gt"]),
        "avg_latency_ms": round(total_ms / max(1, len(records)), 1),
    }
    return summary


def main() -> int:
    gt_path = SCID_DIR / "gt.json"
    ocr_path = SCID_DIR / "ocr.json"
    zip_path = SCID_DIR / "testA_images.zip"
    if not (gt_path.is_file() and ocr_path.is_file() and zip_path.is_file()):
        print("未检测到完整 SCID testA 数据集，跳过基准评测。")
        return 0

    gt = json.loads(gt_path.read_text(encoding="utf-8"))
    ocr = json.loads(ocr_path.read_text(encoding="utf-8"))

    by_type: dict[str, list[str]] = defaultdict(list)
    for fname, item in gt.items():
        if isinstance(item, dict) and fname in ocr:
            by_type[_classify_gt(item)].append(fname)

    rng = random.Random(42)
    sample_a: list[tuple[str, str]] = []
    sample_b: list[tuple[str, str]] = []
    for bucket in ("quota", "toll", "rail_bus_air", "taxi"):
        pool = list(by_type[bucket])
        rng.shuffle(pool)
        for fname in pool[:100]:
            sample_a.append((bucket, fname))
        for fname in pool[:20]:
            sample_b.append((bucket, fname))

    # Layer A: 纯文本抽取器对 ocr.json 分层抽样 400 张
    rec_a: list[tuple[str, dict, dict, int]] = []
    for bucket, fname in sample_a:
        texts = ((ocr.get(fname) or {}).get("content_ann") or {}).get("texts") or []
        t0 = time.perf_counter()
        fields = extract_fields_from_text("\n".join(str(t) for t in texts))
        ms = int((time.perf_counter() - t0) * 1000)
        rec_a.append((bucket, gt[fname], dict(fields), ms))
    sum_a = _score_predictions(rec_a)

    # Layer B: 从 testA_images.zip 流式读取 80 张原图，端到端跑 RapidOCR + 抽取器
    rec_b: list[tuple[str, dict, dict, int]] = []
    with zipfile.ZipFile(zip_path) as zf:
        for bucket, fname in sample_b:
            member = f"Image/{fname}"
            raw_bytes = zf.read(member)
            t0 = time.perf_counter()
            ev = extract_voucher(raw_bytes, media_type="image/jpeg", filename=fname)
            ms = int((time.perf_counter() - t0) * 1000)
            pred = {
                "amount": (ev.amount if ev else "") or "",
                "invoice_number": (ev.invoice_number if ev else "") or "",
                "invoice_code": (ev.invoice_code if ev else "") or "",
                "issue_date": (ev.issue_date if ev else "") or "",
            }
            rec_b.append((bucket, gt[fname], pred, ms))
    sum_b = _score_predictions(rec_b)

    print("=== SCID testA 分层分布 ===", {k: len(v) for k, v in by_type.items()})
    print("\n=== Layer A: ocr.json 文本抽取器 (400 张: 每类 100 张) ===")
    for k, row in sum_a.items():
        print(f"  {k:<12}: {row}")

    print("\n=== Layer B: 原始 JPEG 流式端到端 RapidOCR + 抽取器 (80 张: 每类 20 张) ===")
    for k, row in sum_b.items():
        print(f"  {k:<12}: {row}")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    raise SystemExit(main())
