"""管理员可改的制度参数。种子文件仍是缺省值，保存后的数值只影响新单据。"""

from __future__ import annotations

import copy
import json
import uuid
from decimal import Decimal, InvalidOperation

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.enterprise.company_data import CATEGORIES
from backend.enterprise.models import AuditLog, DelegateSetting, Department, Employee, PolicySetting, utcnow
from backend.shared.cache import CacheClient
from backend.shared.money import format_yuan, parse_yuan

RANK_ORDER = ("员工", "主管", "经理", "总监")
RULE_KEYS = (
    "investigation_threshold",
    "hugging_ratio",
    "hugging_min_history",
    "pattern_window_days",
    "no_invoice_frequency_at",
    "similarity_medium_at",
    "split_min_count",
    "split_min_ratio",
    "split_window_hours",
)
INTEGER_RULES = {
    "hugging_min_history": (1, 20),
    "pattern_window_days": (1, 366),
    "no_invoice_frequency_at": (2, 30),
    "split_min_count": (2, 20),
    "split_window_hours": (1, 168),
}
RATIO_RULES = {
    "hugging_ratio": (Decimal("0.01"), Decimal("0.99")),
    "similarity_medium_at": (Decimal("0.01"), Decimal("1.00")),
    "split_min_ratio": (Decimal("0.01"), Decimal("0.99")),
}
RULE_LABELS = {
    "investigation_threshold": "调查金额阈值",
    "hugging_ratio": "贴线比例",
    "hugging_min_history": "贴线所需历史笔数",
    "pattern_window_days": "模式统计天数",
    "no_invoice_frequency_at": "无票频次阈值",
    "similarity_medium_at": "相似票据分数",
    "split_min_count": "拆单最少笔数",
    "split_min_ratio": "拆单金额比例",
    "split_window_hours": "拆单时间窗",
}
MAX_YUAN_FEN = 100_000_000


class PolicyError(Exception):
    def __init__(self, status_code: int, detail: str):
        self.status_code = status_code
        self.detail = detail


def _employee_dict(row: Employee) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "email": row.email,
        "department_id": row.department_id,
        "department_name": row.department_name,
        "rank": row.rank,
        "city": row.city,
        "manager_id": row.manager_id,
    }


def db_people_map(db: Session, fallback: dict[str, dict], *, cache: CacheClient | None = None) -> dict[str, dict]:
    def _load() -> dict[str, dict]:
        rows = db.scalars(select(Employee).where(Employee.active.is_(True))).all()
        if not rows:
            return copy.deepcopy(fallback)
        return {row.id: _employee_dict(row) for row in rows}

    if cache is not None:
        return cache.get_or_load("org:people", 120, _load, clone=True)
    return _load()


def effective_company(base: dict, db: Session, *, cache: CacheClient | None = None) -> dict:
    def _load() -> dict:
        company = copy.deepcopy(base)
        dept_rows = db.scalars(select(Department).order_by(Department.id)).all()
        if dept_rows:
            company["departments"] = [{"id": row.id, "name": row.name} for row in dept_rows]
        emp_rows = db.scalars(select(Employee).where(Employee.active.is_(True)).order_by(Employee.id)).all()
        if emp_rows:
            company["employees"] = [_employee_dict(row) for row in emp_rows]
        delegates = db.get(DelegateSetting, "current")
        if delegates is not None:
            company["delegates"] = {
                "level1": delegates.level1,
                "finance": delegates.finance,
                "finance_delegate": delegates.finance_delegate,
            }
        saved = _saved(db)
        if saved is None:
            return company
        standards = saved.get("standards")
        no_invoice = saved.get("no_invoice")
        rules = saved.get("rules")
        if isinstance(standards, dict):
            merged_standards = copy.deepcopy(company["standards"])
            for rank, row in standards.items():
                if isinstance(row, dict):
                    merged_standards.setdefault(rank, {}).update(row)
            company["standards"] = merged_standards
        if isinstance(no_invoice, dict):
            company["no_invoice"] = no_invoice
        if isinstance(rules, dict):
            for key in RULE_KEYS:
                if key in rules:
                    company["rules"][key] = rules[key]
        return company

    if cache is not None:
        return cache.get_or_load("policy:effective", 120, _load, clone=True)
    return _load()


def read_delegates(db: Session, company: dict) -> dict:
    row = db.get(DelegateSetting, "current")
    if row is None:
        return dict(company["delegates"])
    return {"level1": row.level1, "finance": row.finance, "finance_delegate": row.finance_delegate}


def write_delegates(
    db: Session,
    company: dict,
    actor: str,
    payload: dict,
    *,
    cache: CacheClient | None = None,
) -> dict:
    if not payload.get("confirm"):
        raise PolicyError(400, "请确认这次修改")
    known = {person["id"] for person in company["employees"]}
    labels = {"level1": "一级代理人", "finance": "财务审核人", "finance_delegate": "财务代理人"}
    chosen = {}
    for key, label in labels.items():
        value = str(payload.get(key) or "").strip()
        if value not in known:
            raise PolicyError(400, f"请选择在职的{label}")
        chosen[key] = value
    row = db.get(DelegateSetting, "current")
    before = read_delegates(db, company)
    if row is None:
        row = DelegateSetting(id="current", **chosen)
        db.add(row)
    else:
        row.level1 = chosen["level1"]
        row.finance = chosen["finance"]
        row.finance_delegate = chosen["finance_delegate"]
    db.add(
        AuditLog(
            id=str(uuid.uuid4()),
            actor=actor,
            action="delegates_update",
            object_id="delegates",
            before=json.dumps(before, ensure_ascii=False),
            after=json.dumps(chosen, ensure_ascii=False),
            channel="ADMIN",
        )
    )
    db.commit()
    if cache is not None:
        cache.delete("policy:effective")
    return chosen


def public_policy(company: dict) -> dict:
    ranks = _ranks(company)
    standards = {
        rank: {category: company["standards"][rank][category] for category in CATEGORIES}
        for rank in ranks
    }
    no_invoice = {
        rank: {
            "single": company["no_invoice"][rank]["single"],
            "annual": company["no_invoice"][rank]["annual"],
        }
        for rank in ranks
    }
    rules = {key: company["rules"][key] for key in RULE_KEYS}
    return {"standards": standards, "no_invoice": no_invoice, "rules": rules}


def write_policy(
    db: Session,
    base: dict,
    actor: str,
    payload: dict,
    *,
    cache: CacheClient | None = None,
) -> dict:
    if not payload.get("confirm"):
        raise PolicyError(400, "请确认这次修改")
    normalized = normalize_policy(base, payload)
    before = public_policy(effective_company(base, db))
    row = db.get(PolicySetting, "current")
    if row is None:
        row = PolicySetting(id="current", payload_json="{}")
        db.add(row)
    row.payload_json = json.dumps(normalized, ensure_ascii=False)
    row.updated_at = utcnow().isoformat()
    earlier, later = _diff(before, normalized)
    db.add(
        AuditLog(
            id=str(uuid.uuid4()),
            actor=actor,
            action="policy_update",
            object_id="policy",
            before=earlier,
            after=later,
            channel="ADMIN",
        )
    )
    db.commit()
    if cache is not None:
        cache.delete("policy:effective")
    return normalized


def normalize_policy(base: dict, payload: dict) -> dict:
    ranks = _ranks(base)
    standards_in = payload.get("standards")
    no_invoice_in = payload.get("no_invoice")
    rules_in = payload.get("rules")
    if not isinstance(standards_in, dict) or not isinstance(no_invoice_in, dict) or not isinstance(rules_in, dict):
        raise PolicyError(400, "请提交完整的标准、无票限额和风险参数")
    if set(standards_in) != set(ranks) or set(no_invoice_in) != set(ranks):
        raise PolicyError(400, "职级需要与当前公司一致")
    standards: dict[str, dict[str, str | None]] = {}
    for rank in ranks:
        row = standards_in[rank]
        if not isinstance(row, dict) or set(row) != set(CATEGORIES):
            raise PolicyError(400, f"请填写{rank}的全部类别标准")
        standards[rank] = {}
        for category in CATEGORIES:
            current = base["standards"][rank][category]
            standards[rank][category] = _standard_amount(rank, category, row[category], current is None)
    no_invoice: dict[str, dict[str, str]] = {}
    for rank in ranks:
        row = no_invoice_in[rank]
        if not isinstance(row, dict):
            raise PolicyError(400, f"请填写{rank}的无票限额")
        single = _yuan(row.get("single"), f"{rank}无票单次上限")
        annual = _yuan(row.get("annual"), f"{rank}无票年度上限")
        if _fen(single) > _fen(annual):
            raise PolicyError(400, f"{rank}的无票单次上限不能高于年度上限")
        no_invoice[rank] = {"single": single, "annual": annual}
    unknown = set(rules_in) - set(RULE_KEYS)
    if unknown or set(rules_in) != set(RULE_KEYS):
        raise PolicyError(400, "请提交全部风险参数")
    rules: dict[str, str | int] = {}
    rules["investigation_threshold"] = _yuan(rules_in.get("investigation_threshold"), RULE_LABELS["investigation_threshold"])
    for key, bounds in RATIO_RULES.items():
        rules[key] = _ratio(rules_in.get(key), bounds[0], bounds[1], RULE_LABELS[key])
    for key, int_bounds in INTEGER_RULES.items():
        rules[key] = _integer(rules_in.get(key), int_bounds[0], int_bounds[1], RULE_LABELS[key])
    return {"standards": standards, "no_invoice": no_invoice, "rules": rules}


def _saved(db: Session) -> dict | None:
    row = db.get(PolicySetting, "current")
    if row is None:
        return None
    try:
        data = json.loads(row.payload_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(data, dict):
        return None
    return data


def _ranks(company: dict) -> list[str]:
    present = set(company["standards"])
    ordered = [rank for rank in RANK_ORDER if rank in present]
    ordered.extend(rank for rank in company["standards"] if rank not in ordered)
    return ordered


def _standard_amount(rank: str, category: str, value, locked_empty: bool) -> str | None:
    if value is None or (isinstance(value, str) and not value.strip()):
        if locked_empty:
            return None
        raise PolicyError(400, f"请填写{rank}的{category}标准")
    if locked_empty:
        raise PolicyError(400, f"{rank}的{category}是禁用项，不能改成金额")
    return _yuan(value, f"{rank}{category}标准")


def _yuan(value, label: str) -> str:
    if isinstance(value, bool):
        raise PolicyError(400, f"{label}格式不正确")
    if isinstance(value, (int, float)):
        value = str(value)
    if not isinstance(value, str):
        raise PolicyError(400, f"{label}格式不正确")
    try:
        fen = parse_yuan(value.strip())
    except ValueError as exc:
        raise PolicyError(400, f"{label}格式不正确") from exc
    if fen <= 0 or fen > MAX_YUAN_FEN:
        raise PolicyError(400, f"{label}超出允许范围")
    return format_yuan(fen)


def _fen(value: str) -> int:
    return parse_yuan(value)


def _ratio(value, low: Decimal, high: Decimal, label: str) -> str:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise PolicyError(400, f"{label}格式不正确")
    try:
        amount = Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise PolicyError(400, f"{label}格式不正确") from exc
    if amount != amount.quantize(Decimal("0.01")):
        raise PolicyError(400, f"{label}最多两位小数")
    if amount < low or amount > high:
        raise PolicyError(400, f"{label}超出允许范围")
    return f"{amount:.2f}"


def _integer(value, low: int, high: int, label: str) -> int:
    if isinstance(value, bool):
        raise PolicyError(400, f"{label}格式不正确")
    if isinstance(value, str):
        text = value.strip()
        if not text.isdigit():
            raise PolicyError(400, f"{label}需要是整数")
        value = int(text)
    if not isinstance(value, int):
        raise PolicyError(400, f"{label}需要是整数")
    if value < low or value > high:
        raise PolicyError(400, f"{label}超出允许范围")
    return value


def _diff(before: dict, after: dict) -> tuple[str, str]:
    earlier: list[str] = []
    later: list[str] = []
    for rank, categories in after["standards"].items():
        for category, value in categories.items():
            old = before["standards"][rank][category]
            if old != value:
                earlier.append(f"{rank}{category} {old}")
                later.append(f"{rank}{category} {value}")
    for rank, limits in after["no_invoice"].items():
        for field, label in (("single", "无票单次"), ("annual", "无票年度")):
            old = before["no_invoice"][rank][field]
            if old != limits[field]:
                earlier.append(f"{rank}{label} {old}")
                later.append(f"{rank}{label} {limits[field]}")
    for key in RULE_KEYS:
        if before["rules"][key] != after["rules"][key]:
            earlier.append(f"{RULE_LABELS[key]} {before['rules'][key]}")
            later.append(f"{RULE_LABELS[key]} {after['rules'][key]}")
    if not later:
        return "没有改动", "没有改动"
    return "；".join(earlier), "；".join(later)
