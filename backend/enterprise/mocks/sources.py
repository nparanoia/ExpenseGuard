"""演示数据源（实现 EnterpriseSources 协议）。覆盖多员工与带时间戳的差旅/考勤/日程时间线。"""

from __future__ import annotations

from backend.enterprise.adapters.protocol import ADAPTER_DIMENSIONS, ADAPTER_NAMES, SourceResult
from backend.enterprise.adapters.registry import AdapterRegistry, _filter_dates

# 号码 -> (查验结果, 查验金额)。未列出的号码按票面金额视为查验有效。
SPECIAL_INVOICES = {
    "VOID-001": ("void", "80.00"),
    "NONE-001": ("not_found", "80.00"),
    "TAMPER-001": ("valid", "10.00"),
}

RESULT_TEXT = {"valid": "有效", "void": "作废", "not_found": "不存在"}

FIXTURES: dict[str, dict] = {
    "E012": {
        "attendance": [
            {
                "id": "att-e012-20260302",
                "employee_id": "E012",
                "date": "2026-03-02",
                "city": "上海",
                "check_in": "09:06",
                "check_out": "18:20",
            },
            {
                "id": "att-e012-20260314",
                "employee_id": "E012",
                "date": "2026-03-14",
                "city": "上海",
                "check_in": "09:05",
                "check_out": "12:00",
                "note": "上午上海打卡后下午赴杭州出差",
            },
            {
                "id": "att-e012-20260316",
                "employee_id": "E012",
                "date": "2026-03-16",
                "city": "上海",
                "check_in": "09:02",
                "check_out": "18:30",
            },
        ],
        "travel_orders": [
            {
                "id": "tr-e012-20260314-hz",
                "employee_id": "E012",
                "depart_city": "上海",
                "city": "杭州",
                "start": "2026-03-14",
                "end": "2026-03-15",
                "depart_at": "2026-03-14T15:30",
                "arrive_at": "2026-03-14T16:30",
                "mode": "高铁 G7521",
                "purpose": "杭州客户现场联调",
            }
        ],
        "calendar": [
            {
                "id": "cal-e012-20260302",
                "employee_id": "E012",
                "date": "2026-03-02",
                "city": "上海",
                "title": "在岗",
            },
            {
                "id": "cal-e012-20260314-hz",
                "employee_id": "E012",
                "date": "2026-03-14",
                "city": "杭州",
                "time_range": "18:00-20:00",
                "title": "杭州客户现场联调会议",
            },
            {
                "id": "cal-e012-20260316",
                "employee_id": "E012",
                "date": "2026-03-16",
                "city": "上海",
                "time_range": "09:30-18:00",
                "title": "全天研发周会与代码评审",
            },
        ],
        "crm_lookup": {
            "id": "crm-e012-empty",
            "company": "",
            "companies": [],
            "visits": [],
        },
    },
    "E010": {
        "attendance": [
            {
                "id": "att-e010-20260302",
                "employee_id": "E010",
                "date": "2026-03-02",
                "city": "上海",
                "check_in": "09:00",
                "check_out": "19:10",
            }
        ],
        "travel_orders": [],
        "calendar": [
            {
                "id": "cal-e010-20260302",
                "employee_id": "E010",
                "date": "2026-03-02",
                "city": "上海",
                "time_range": "18:30-20:30",
                "title": "华星软件技术架构沟通晚餐",
            }
        ],
        "crm_lookup": {
            "id": "crm-e010-huaxing",
            "company": "华星软件",
            "companies": ["华星软件"],
            "visits": [{"company": "华星软件", "date": "2026-03-02", "owner": "E010"}],
        },
    },
    "E020": {
        "attendance": [
            {
                "id": "att-e020-20260310",
                "employee_id": "E020",
                "date": "2026-03-10",
                "city": "深圳",
                "check_in": "09:30",
                "check_out": "18:00",
            }
        ],
        "travel_orders": [
            {
                "id": "tr-e020-20260310-sz",
                "employee_id": "E020",
                "depart_city": "上海",
                "city": "深圳",
                "start": "2026-03-10",
                "end": "2026-03-11",
                "depart_at": "2026-03-10T07:30",
                "arrive_at": "2026-03-10T09:50",
                "mode": "航班 CZ3502",
            }
        ],
        "calendar": [
            {
                "id": "cal-e020-20260310",
                "employee_id": "E020",
                "date": "2026-03-10",
                "city": "深圳",
                "title": "远景物流季度续约洽谈",
            }
        ],
        "crm_lookup": {
            "id": "crm-e020-sales",
            "company": "远景物流",
            "companies": ["远景物流", "星辰科技"],
            "visits": [
                {"company": "远景物流", "date": "2026-03-10", "owner": "E020"},
                {"company": "星辰科技", "date": "2026-02-01", "owner": "E020"},
            ],
        },
    },
    "E013": {
        "attendance": [
            {
                "id": "att-e013-20260312",
                "employee_id": "E013",
                "date": "2026-03-12",
                "city": "上海",
                "check_in": "09:10",
                "check_out": "22:15",
            }
        ],
        "travel_orders": [],
        "calendar": [
            {
                "id": "cal-e013-20260312",
                "employee_id": "E013",
                "date": "2026-03-12",
                "city": "上海",
                "time_range": "20:00-22:00",
                "title": "线上发布值班",
            }
        ],
        "crm_lookup": None,
    },
}


def default_enabled() -> dict[str, bool]:
    return {name: True for name in ADAPTER_NAMES}


def invoice_records(lines: list[dict]) -> list[dict]:
    records = []
    for line in lines:
        voucher = line.get("primary_voucher") or {}
        number = voucher.get("invoice_number")
        code = voucher.get("invoice_code")
        if not number or not code:
            continue
        if number in SPECIAL_INVOICES:
            result, amount = SPECIAL_INVOICES[number]
        else:
            result, amount = "valid", str(voucher.get("stated_amount") or "")
        records.append(
            {
                "id": f"ver-{number}-{result}",
                "invoice_code": code,
                "invoice_number": number,
                "result": result,
                "amount": amount,
            }
        )
    return records


class MockEnterpriseSources:
    """澄川科技内网仿真数据源（满足 EnterpriseSources 协议）。"""

    def invoice_verify(self, lines: list[dict]) -> SourceResult:
        return SourceResult(
            available=True,
            dimension=ADAPTER_DIMENSIONS["invoice_verify"],
            records=invoice_records(lines),
        )

    def attendance(self, employee_id: str, dates: list[str] | None = None) -> SourceResult:
        person = FIXTURES.get(employee_id, {})
        records = _filter_dates(person.get("attendance") or [], dates)
        return SourceResult(
            available=True,
            dimension=ADAPTER_DIMENSIONS["attendance"],
            records=records,
        )

    def travel(self, employee_id: str, dates: list[str] | None = None) -> SourceResult:
        person = FIXTURES.get(employee_id, {})
        records = _filter_dates(person.get("travel_orders") or [], dates, range_mode=True)
        return SourceResult(
            available=True,
            dimension=ADAPTER_DIMENSIONS["travel"],
            records=records,
        )

    def calendar(self, employee_id: str, dates: list[str] | None = None) -> SourceResult:
        person = FIXTURES.get(employee_id, {})
        records = _filter_dates(person.get("calendar") or [], dates)
        return SourceResult(
            available=True,
            dimension=ADAPTER_DIMENSIONS["calendar"],
            records=records,
        )

    def crm_lookup(self, employee_id: str, client_name: str = "") -> SourceResult:
        del client_name
        person = FIXTURES.get(employee_id, {})
        return SourceResult(
            available=True,
            dimension=ADAPTER_DIMENSIONS["crm"],
            lookup=person.get("crm_lookup"),
        )

    def receipt_similarity(self, sha256s: list[str]) -> SourceResult:
        del sha256s
        return SourceResult(available=True, dimension="相似票据", records=[])


def build_live_context(
    employee_id: str,
    history: list[dict],
    occupied: list[dict],
    lines: list[dict],
    enabled: dict[str, bool] | None = None,
    *,
    client_name: str = "",
) -> tuple[dict, list[str]]:
    registry = AdapterRegistry(MockEnterpriseSources(), enabled=enabled)
    return registry.build_context(employee_id, history, occupied, lines, client_name=client_name)
