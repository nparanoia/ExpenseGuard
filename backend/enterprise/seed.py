"""把澄川科技员工和演示账号写入企业库。重复执行不会覆盖已有单据。"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.enterprise.models import BindingCode, Department, Employee, User
from backend.enterprise.security import hash_binding, hash_password

DEMO_EMPLOYEE = "E012"
FINANCE_IDS = {"E003", "E004"}
AUDITOR_EMAIL = "auditor@example.com"


def seed_org(db: Session, company: dict) -> None:
    """将部门与员工主数据幂等写入数据库。"""
    changed = False
    if not db.scalar(select(func.count()).select_from(Department)):
        for dept in company.get("departments", []):
            db.add(Department(id=dept["id"], name=dept["name"]))
        changed = True
    if not db.scalar(select(func.count()).select_from(Employee)):
        for person in company.get("employees", []):
            db.add(
                Employee(
                    id=person["id"],
                    name=person["name"],
                    email=person["email"],
                    department_id=person["department_id"],
                    department_name=person["department_name"],
                    rank=person["rank"],
                    city=person.get("city") or "上海",
                    manager_id=person.get("manager_id"),
                    active=True,
                )
            )
        changed = True
    if changed:
        db.commit()


def seed(db: Session, company: dict, *, password: str, pepper: str, binding_code: str) -> None:
    seed_org(db, company)
    existing = db.scalar(select(func.count()).select_from(User))
    if existing:
        return
    managers = {person["manager_id"] for person in company["employees"] if person.get("manager_id")}
    for person in company["employees"]:
        roles = ["employee"]
        if person["id"] in managers:
            roles.append("manager")
        if person["id"] in FINANCE_IDS:
            roles.append("finance")
        db.add(
            User(
                id=str(uuid.uuid4()),
                email=person["email"],
                password_hash=hash_password(password),
                employee_id=person["id"],
                roles=",".join(roles),
                name=person["name"],
            )
        )
    db.add(
        User(
            id=str(uuid.uuid4()),
            email="admin@example.com",
            password_hash=hash_password(password),
            employee_id=None,
            roles="admin",
            name="系统管理员",
        )
    )
    db.add(
        User(
            id=str(uuid.uuid4()),
            email=AUDITOR_EMAIL,
            password_hash=hash_password(password),
            employee_id=None,
            roles="audit",
            name="审计员",
        )
    )
    db.add(
        BindingCode(
            id=str(uuid.uuid4()),
            employee_id=DEMO_EMPLOYEE,
            code_hash=hash_binding(binding_code, pepper),
            revoked=False,
        )
    )
    db.commit()


def ensure_auditor(db: Session, password: str) -> None:
    """旧库在第一次播种时还没有审计账号。缺了就补一个，不改已有用户。"""
    found = db.scalars(select(User).where(User.email == AUDITOR_EMAIL)).first()
    if found:
        return
    db.add(
        User(
            id=str(uuid.uuid4()),
            email=AUDITOR_EMAIL,
            password_hash=hash_password(password),
            employee_id=None,
            roles="audit",
            name="审计员",
        )
    )
    db.commit()
