"""对一笔不走快速通道的无票单据做一次真实调查。不打印密钥。"""

from __future__ import annotations

from backend.enterprise.agents.investigate import apply_investigation
from backend.enterprise.company_data import load_company
from backend.enterprise.risk.evaluate import judge
from backend.shared.env import load_local_env


def main() -> int:
    load_local_env()
    company = load_company()
    case = {
        "employee_id": "E012",
        "adapters_disabled": ["invoice_verify"],
        "claim": {
            "reason": "晚间加班后返回",
            "lines": [
                {
                    "amount": "40.00",
                    "spent_date": "2026-03-02",
                    "spent_at": None,
                    "category": "交通",
                    "quantity": 1,
                    "merchant": "申程出租",
                    "description": "加班后打车",
                    "city": "上海",
                    "no_invoice": True,
                    "explanation": "未取得发票，主管知情",
                    "primary_voucher": {
                        "id": "v-smoke",
                        "kind": "statement",
                        "trust": "L3",
                        "invoice_code": None,
                        "invoice_number": None,
                        "stated_amount": "40.00",
                        "item_name": "无票说明",
                        "seller": "申程出租",
                    },
                    "supplements": [],
                }
            ],
        },
        "context": {
            "occupied_invoices": [],
            "invoice_verify": [],
            "attendance": [
                {
                    "id": "att-e012-20260302",
                    "employee_id": "E012",
                    "date": "2026-03-02",
                    "city": "上海",
                    "check_in": "09:06",
                }
            ],
            "travel_orders": [],
            "calendar": [],
            "crm_lookup": None,
            "history": [],
            "receipt_similarity": [],
        },
    }
    judged = judge(case, company)
    result = apply_investigation(case, judged, company=company)
    print("model:", result["model"])
    print("risk:", result["prediction"]["risk"])
    print("fast_path:", result["prediction"]["fast_path"])
    print("status:", result["prediction"]["status"])
    for line in result["evidence_chain"]:
        print(line)
    return 0 if result["model"] == "deepseek-flash" else 1


if __name__ == "__main__":
    raise SystemExit(main())
