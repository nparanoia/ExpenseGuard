"""Adapter 注册表：统一执行开关裁剪、降级标记与只读查询。"""

from __future__ import annotations

from backend.enterprise.adapters.protocol import ADAPTER_DIMENSIONS, ADAPTER_NAMES, EnterpriseSources, SourceResult


def _filter_dates(records: list[dict], dates: list[str] | None, *, range_mode: bool = False) -> list[dict]:
    if not dates:
        return list(records)
    wanted = {d[:10] for d in dates if d}
    if not wanted:
        return list(records)
    matched: list[dict] = []
    for rec in records:
        if range_mode:
            start = str(rec.get("start") or "")[:10]
            end = str(rec.get("end") or start)[:10]
            if any(start <= d <= end for d in wanted):
                matched.append(rec)
        else:
            day = str(rec.get("date") or "")[:10]
            if day in wanted:
                matched.append(rec)
    return matched


class ContextBackedSources:
    """将已序列化的案件上下文包装为 EnterpriseSources，供异步 Agent 只读查询。"""

    def __init__(self, context: dict) -> None:
        self._context = context or {}

    def invoice_verify(self, lines: list[dict]) -> SourceResult:
        del lines
        return SourceResult(
            available=True,
            dimension=ADAPTER_DIMENSIONS["invoice_verify"],
            records=list(self._context.get("invoice_verify") or []),
        )

    def attendance(self, employee_id: str, dates: list[str] | None = None) -> SourceResult:
        del employee_id
        records = _filter_dates(self._context.get("attendance") or [], dates)
        return SourceResult(available=True, dimension=ADAPTER_DIMENSIONS["attendance"], records=records)

    def travel(self, employee_id: str, dates: list[str] | None = None) -> SourceResult:
        del employee_id
        records = _filter_dates(self._context.get("travel_orders") or [], dates, range_mode=True)
        return SourceResult(available=True, dimension=ADAPTER_DIMENSIONS["travel"], records=records)

    def calendar(self, employee_id: str, dates: list[str] | None = None) -> SourceResult:
        del employee_id
        records = _filter_dates(self._context.get("calendar") or [], dates)
        return SourceResult(available=True, dimension=ADAPTER_DIMENSIONS["calendar"], records=records)

    def crm_lookup(self, employee_id: str, client_name: str = "") -> SourceResult:
        del employee_id, client_name
        return SourceResult(
            available=True,
            dimension=ADAPTER_DIMENSIONS["crm"],
            lookup=self._context.get("crm_lookup"),
        )

    def receipt_similarity(self, sha256s: list[str]) -> SourceResult:
        del sha256s
        return SourceResult(
            available=True,
            dimension="相似票据",
            records=list(self._context.get("receipt_similarity") or []),
        )


class AdapterRegistry:
    def __init__(self, sources: EnterpriseSources, enabled: dict[str, bool] | None = None) -> None:
        self.sources = sources
        self.flags = {name: True for name in ADAPTER_NAMES}
        if enabled:
            for name in ADAPTER_NAMES:
                if name in enabled:
                    self.flags[name] = bool(enabled[name])

    def is_enabled(self, name: str) -> bool:
        return self.flags.get(name, True)

    def disabled_names(self) -> list[str]:
        return [name for name in ADAPTER_NAMES if not self.is_enabled(name)]

    def disabled_dimensions(self) -> list[str]:
        return [ADAPTER_DIMENSIONS[name] for name in self.disabled_names()]

    def query_invoice(self, lines: list[dict]) -> SourceResult:
        if not self.is_enabled("invoice_verify"):
            return SourceResult(available=False, dimension=ADAPTER_DIMENSIONS["invoice_verify"])
        return self.sources.invoice_verify(lines)

    def query_attendance(self, employee_id: str, dates: list[str] | None = None) -> SourceResult:
        if not self.is_enabled("attendance"):
            return SourceResult(available=False, dimension=ADAPTER_DIMENSIONS["attendance"])
        return self.sources.attendance(employee_id, dates=dates)

    def query_travel(self, employee_id: str, dates: list[str] | None = None) -> SourceResult:
        if not self.is_enabled("travel"):
            return SourceResult(available=False, dimension=ADAPTER_DIMENSIONS["travel"])
        return self.sources.travel(employee_id, dates=dates)

    def query_calendar(self, employee_id: str, dates: list[str] | None = None) -> SourceResult:
        if not self.is_enabled("calendar"):
            return SourceResult(available=False, dimension=ADAPTER_DIMENSIONS["calendar"])
        return self.sources.calendar(employee_id, dates=dates)

    def query_crm(self, employee_id: str, client_name: str = "") -> SourceResult:
        if not self.is_enabled("crm"):
            return SourceResult(available=False, dimension=ADAPTER_DIMENSIONS["crm"])
        return self.sources.crm_lookup(employee_id, client_name=client_name)

    def query_similarity(self, sha256s: list[str]) -> SourceResult:
        return self.sources.receipt_similarity(sha256s)

    def build_context(
        self,
        employee_id: str,
        history: list[dict],
        occupied: list[dict],
        lines: list[dict],
        *,
        client_name: str = "",
    ) -> tuple[dict, list[str]]:
        sha256s = [
            str((line.get("primary_voucher") or {}).get("sha256") or "")
            for line in lines
            if (line.get("primary_voucher") or {}).get("sha256")
        ]
        inv = self.query_invoice(lines)
        att = self.query_attendance(employee_id)
        tr = self.query_travel(employee_id)
        cal = self.query_calendar(employee_id)
        crm = self.query_crm(employee_id, client_name=client_name)
        sim = self.query_similarity(sha256s)
        context = {
            "occupied_invoices": occupied,
            "invoice_verify": inv.records if inv.available else [],
            "attendance": att.records if att.available else [],
            "travel_orders": tr.records if tr.available else [],
            "calendar": cal.records if cal.available else [],
            "crm_lookup": crm.lookup if crm.available else None,
            "history": history,
            "receipt_similarity": sim.records if sim.available else [],
        }
        return context, self.disabled_names()
