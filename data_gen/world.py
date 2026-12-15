"""仿真公司主数据、私人账本和《费用报销管理办法》。"""

from __future__ import annotations

from data_gen.standards import (
    ADMIN_MANAGER,
    ADMIN_SUPERVISOR,
    AS_OF,
    CEO,
    DEPARTMENTS,
    FINANCE,
    FINANCE_DELEGATE,
    FINANCE_STAFF,
    FORBIDDEN,
    HOME_CITY,
    HUGGING_MIN_HISTORY,
    HUGGING_RATIO,
    INVESTIGATION_THRESHOLD,
    LEDGER_EMPLOYEES,
    LEVEL1_DELEGATE,
    NO_INVOICE_FREQUENCY_AT,
    NO_INVOICE_LIMITS,
    PATTERN_WINDOW_DAYS,
    RD_MANAGER,
    RD_SUPERVISOR,
    SALES_MANAGER,
    SALES_SUPERVISOR,
    SIMILARITY_MEDIUM_AT,
    SPLIT_MIN_COUNT,
    SPLIT_MIN_RATIO,
    SPLIT_WINDOW_HOURS,
    STANDARDS,
)

EXEC = "D-EXEC"
FIN = "D-FIN"
RD = "D-RD"
SALES = "D-SALES"
ADMIN = "D-ADMIN"

NAMES = (
    "顾承安",
    "沈昭宁",
    "梁知夏",
    "叶晚晴",
    "韩述",
    "乔明澈",
    "苏小满",
    "陈见鹿",
    "周晚宁",
    "吴清和",
    "郑南星",
    "冯纸年",
    "周衡",
    "宋迟",
    "林深时",
    "许知年",
    "何清越",
    "江采萍",
    "吴石页",
    "郑明川",
    "冯晚舟",
    "陈南风",
    "苏见川",
    "李听白",
    "张晚来",
    "钱远山",
    "孙纸短",
    "朱星河",
    "许南乔",
    "唐见山",
    "曹明野",
    "丁西洲",
    "沈小满",
    "韩听澜",
    "杨晚白",
    "朱清和",
    "秦川宁",
    "尤星迟",
    "许纸年",
    "吕南风",
    "施晚舟",
    "孔见鹿",
    "裴清让",
    "江晚吟",
    "严清越",
    "华明川",
    "金采萍",
    "魏石页",
    "陶南星",
    "姜纸年",
)


def _person(eid: str, name: str, department_id: str, rank: str, title: str, manager_id: str | None) -> dict:
    department = next(item for item in DEPARTMENTS if item["id"] == department_id)
    return {
        "id": eid,
        "name": name,
        "email": f"{eid.lower()}@example.com",
        "department_id": department_id,
        "department_name": department["name"],
        "rank": rank,
        "title": title,
        "manager_id": manager_id,
        "base_city": HOME_CITY,
    }


def build_employees() -> list[dict]:
    names = iter(NAMES)
    rows: list[dict] = []

    def add(eid: str, department_id: str, rank: str, title: str, manager_id: str | None) -> None:
        rows.append(_person(eid, next(names), department_id, rank, title, manager_id))

    add(CEO, EXEC, "总监", "总经理", None)
    add(LEVEL1_DELEGATE, EXEC, "总监", "副总经理", CEO)
    add("E048", EXEC, "主管", "经营助理", LEVEL1_DELEGATE)
    add("E049", EXEC, "主管", "总经理助理", LEVEL1_DELEGATE)
    add(FINANCE, FIN, "经理", "财务负责人", CEO)
    add(FINANCE_DELEGATE, FIN, "主管", "财务审核专员", CEO)
    for offset in range(6):
        add(f"E{FINANCE_STAFF_START + offset:03d}", FIN, "员工", "会计", FINANCE)
    add(RD_MANAGER, RD, "经理", "研发经理", CEO)
    add(RD_SUPERVISOR, RD, "主管", "研发主管", RD_MANAGER)
    rd_staff_ids = [f"E{number:03d}" for number in range(12, 20)] + [f"E{number:03d}" for number in range(52, 58)]
    for eid in rd_staff_ids:
        add(eid, RD, "员工", "工程师", RD_MANAGER)
    add(SALES_MANAGER, SALES, "经理", "销售经理", CEO)
    add(SALES_SUPERVISOR, SALES, "主管", "销售主管", SALES_MANAGER)
    for number in range(22, 34):
        add(f"E{number:03d}", SALES, "员工", "销售", SALES_MANAGER)
    add(ADMIN_MANAGER, ADMIN, "经理", "行政经理", CEO)
    add(ADMIN_SUPERVISOR, ADMIN, "主管", "行政主管", ADMIN_MANAGER)
    for number in range(42, 48):
        add(f"E{number:03d}", ADMIN, "员工", "行政专员", ADMIN_MANAGER)

    if next(names, None) is not None:
        raise RuntimeError("姓名表还有剩余")
    if len(rows) != 50:
        raise RuntimeError(f"员工人数应为 50，实际 {len(rows)}")
    ids = [item["id"] for item in rows]
    if len(ids) != len(set(ids)):
        raise RuntimeError("员工工号重复")
    return sorted(rows, key=lambda item: item["id"])


FINANCE_STAFF_START = 34


def build_company() -> dict:
    return {
        "schema_version": "1.0",
        "company_name": "澄川科技",
        "as_of": AS_OF,
        "currency": "CNY",
        "delegates": {
            "level1": LEVEL1_DELEGATE,
            "finance": FINANCE,
            "finance_delegate": FINANCE_DELEGATE,
        },
        "departments": list(DEPARTMENTS),
        "employees": build_employees(),
        "standards": STANDARDS,
        "no_invoice": NO_INVOICE_LIMITS,
        "forbidden": [dict(item) for item in FORBIDDEN],
        "rules": {
            "investigation_threshold": INVESTIGATION_THRESHOLD,
            "hugging_ratio": HUGGING_RATIO,
            "hugging_min_history": HUGGING_MIN_HISTORY,
            "pattern_window_days": PATTERN_WINDOW_DAYS,
            "no_invoice_frequency_at": NO_INVOICE_FREQUENCY_AT,
            "similarity_medium_at": SIMILARITY_MEDIUM_AT,
            "split_min_count": SPLIT_MIN_COUNT,
            "split_min_ratio": SPLIT_MIN_RATIO,
            "split_window_hours": SPLIT_WINDOW_HOURS,
            "unit": {
                "住宿": "每晚",
                "餐饮": "每人每天",
                "交通": "每天",
                "招待": "每次",
                "办公": "每单",
                "其他": "每单",
            },
        },
    }


def build_private_items() -> list[dict]:
    templates = (
        ("房租", "2500.00", "2026-03-01"),
        ("超市", "86.50", "2026-03-06"),
        ("话费", "39.00", "2026-03-08"),
        ("电影", "45.00", "2026-03-11"),
    )
    items = []
    for eid in LEDGER_EMPLOYEES:
        for index, (note, amount, spent) in enumerate(templates, start=1):
            items.append(
                {
                    "id": f"PVT-{eid}-{index}",
                    "employee_id": eid,
                    "reimbursable": False,
                    "amount": amount,
                    "category": "生活",
                    "spent_date": spent,
                    "merchant": note,
                    "note": f"个人{note}，不报销",
                    "trust": "L3",
                }
            )
    return items


def render_policy(company: dict) -> str:
    def yuan(value: str | None) -> str:
        if value is None:
            return "不适用"
        return f"{value} 元"

    lines = [
        "# 澄川科技费用报销管理办法",
        "",
        "本办法供员工查阅，也作为审核时的制度依据。演示数据以 2026-03-20 为当前日期。",
        "",
        "## 审批",
        "",
        "报销先由部门经理确认业务是否真实，再由财务审核是否符合本办法。总经理没有直属经理时，由副总经理做第一级确认。提交人不能审批自己的单据。同一张单据的两级审批不能是同一个人。",
        "",
        "系统不直接付款。财务审核通过后导出付款清单，再由公司原有财务流程付款。",
        "",
        "单笔合计达到 "
        f"{company['rules']['investigation_threshold']} 元时，除两级审批外，系统还会对照考勤、差旅和客户记录做补充核对。等于标准允许报销，超过标准不予报销。",
        "",
        "## 差旅和日常标准",
        "",
        "住宿按每晚计算，餐饮按每人每天，交通按每天，招待按每次，办公和其他按每单。工作地在上海。到其他城市出差本身不是问题，但同一日期上，发票城市应与考勤、差旅单和日历一致。",
        "",
        "| 类别 | 员工 | 主管 | 经理 | 总监 |",
        "|---|---:|---:|---:|---:|",
    ]
    for category in ("住宿", "餐饮", "交通", "招待", "办公", "其他"):
        cells = [yuan(company["standards"][rank][category]) for rank in ("员工", "主管", "经理", "总监")]
        lines.append(f"| {category} | " + " | ".join(cells) + " |")
    lines.extend(
        [
            "",
            "员工不得报销招待费。主管及以上按上表的每次上限执行。",
            "",
            "## 无票特批",
            "",
            "确无发票、且部门主管知情的小额支出，可以走无票特批。须填写无票说明。无票支出占用单次上限和自然年度上限，并必须由经理确认业务知情、再由财务审核。",
            "",
            "| 职级 | 单次上限 | 年度上限 |",
            "|---|---:|---:|",
        ]
    )
    for rank in ("员工", "主管", "经理", "总监"):
        limits = company["no_invoice"][rank]
        lines.append(f"| {rank} | {limits['single']} 元 | {limits['annual']} 元 |")
    lines.extend(
        [
            "",
            "已驳回或已撤回的无票金额不占用额度。在审、已通过和已归档的金额占用额度。",
            "",
            "## 发票",
            "",
            "同一发票代码和号码不能在在审、已通过或已归档的单据里再次使用。已驳回或已撤回后可以重新使用。查验结果为不存在或作废的发票不予报销。票面金额与查验金额不一致的不予报销。",
            "",
            "聊天截图和现场照片只能作为补充材料，不能代替发票，也不降低已有发票的可信程度。",
            "",
            "## 个人账本",
            "",
            "员工可以在个人账本中记录生活开支。公司只能看到员工主动提交的条目，不能查看未提交的个人账本。私人消费不得报销。",
            "",
            "## 诚信",
            "",
            "不得拆分本应一次报销的费用来规避标准，不得使用与事由不符的票据，不得虚构客户招待。短期多次贴着标准上限报销，会被列为重点核对。",
            "",
        ]
    )
    return "\n".join(lines)
