"""读取澄川科技种子。规则数字以这份文件为准。"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path

from backend.shared.categories import CATEGORIES

ROOT = Path(__file__).resolve().parents[2]
COMPANY_PATH = Path(__file__).resolve().parent / "seeds" / "company.json"

ALL_ADAPTERS = ("invoice_verify", "attendance", "travel", "crm", "calendar")


DEFAULT_INTERCITY_STANDARDS = {
    "员工": "1200.00",
    "主管": "1800.00",
    "经理": "2500.00",
    "总监": "5000.00",
}


@lru_cache(maxsize=1)
def load_company() -> dict:
    company = json.loads(COMPANY_PATH.read_text(encoding="utf-8"))
    for rank, default_cap in DEFAULT_INTERCITY_STANDARDS.items():
        if rank in company.get("standards", {}):
            company["standards"][rank].setdefault("差旅大交通", default_cap)
    company.setdefault("rules", {}).setdefault("unit", {}).setdefault("差旅大交通", "每次")
    return company


def employee_map(company: dict) -> dict[str, dict]:
    return {person["id"]: person for person in company["employees"]}


__all__ = ["ALL_ADAPTERS", "CATEGORIES", "COMPANY_PATH", "ROOT", "employee_map", "load_company"]
