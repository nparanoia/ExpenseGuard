import { useCallback, useEffect, useState } from "react";
import { Eye, RotateCcw, Search } from "lucide-react";
import { apiFetch, apiFetchWithTotal } from "../api/client";
import { RiskPill, StatusPill } from "../components/Badges";
import { STATUS_LABELS } from "../types";
import type { Claim, DepartmentOption } from "../types";

export interface SearchPreset {
  department_id?: string;
  employee?: string;
  month?: string;
}

interface Props {
  preset?: SearchPreset | null;
  onOpenDetail: (claimId: string) => void;
}

const PAGE_SIZE = 20;

export function ClaimSearchPage({ preset, onOpenDetail }: Props) {
  const [departments, setDepartments] = useState<DepartmentOption[]>([]);
  const [departmentId, setDepartmentId] = useState(preset?.department_id || "");
  const [employee, setEmployee] = useState(preset?.employee || "");
  const [status, setStatus] = useState("");
  const [risk, setRisk] = useState("");
  const [channel, setChannel] = useState("");
  const [month, setMonth] = useState(preset?.month || "");
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const [minAmount, setMinAmount] = useState("");
  const [maxAmount, setMaxAmount] = useState("");
  const [q, setQ] = useState("");

  const [rows, setRows] = useState<Claim[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    apiFetch<DepartmentOption[]>("/api/org/departments")
      .then(setDepartments)
      .catch(() => setDepartments([]));
  }, []);

  useEffect(() => {
    if (!preset) return;
    setDepartmentId(preset.department_id || "");
    setEmployee(preset.employee || "");
    setMonth(preset.month || "");
    setOffset(0);
  }, [preset]);

  const runSearch = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams({
        limit: String(PAGE_SIZE),
        offset: String(offset),
      });
      if (departmentId) params.set("department_id", departmentId);
      if (employee.trim()) params.set("employee", employee.trim());
      if (status) params.set("status", status);
      if (risk) params.set("risk", risk);
      if (channel) params.set("channel", channel);
      if (month.trim()) params.set("month", month.trim());
      if (since.trim()) params.set("since", since.trim());
      if (until.trim()) params.set("until", until.trim());
      if (minAmount.trim()) params.set("min_amount", minAmount.trim());
      if (maxAmount.trim()) params.set("max_amount", maxAmount.trim());
      if (q.trim()) params.set("q", q.trim());

      const res = await apiFetchWithTotal<Claim[]>(`/api/claims/search?${params.toString()}`);
      setRows(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : "检索失败");
    } finally {
      setLoading(false);
    }
  }, [offset, departmentId, employee, status, risk, channel, month, since, until, minAmount, maxAmount, q]);

  useEffect(() => {
    void runSearch();
  }, [runSearch]);

  function resetFilters() {
    setDepartmentId("");
    setEmployee("");
    setStatus("");
    setRisk("");
    setChannel("");
    setMonth("");
    setSince("");
    setUntil("");
    setMinAmount("");
    setMaxAmount("");
    setQ("");
    setOffset(0);
  }

  return (
    <div>
      <div className="page-header">
        <div>
          <h2 style={{ marginBottom: 4 }}>多条件报单检索（{total} 条可见结果）</h2>
          <span className="muted">自动受限于当前账号的组织权限范围（财务可查待审/已审；主管可查本团队；审计全局只读）</span>
        </div>
      </div>

      <div className="card">
        <div className="grid-3">
          <label className="field" style={{ marginTop: 0 }}>
            部门 / 团队
            <select
              value={departmentId}
              onChange={(e) => {
                setDepartmentId(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">全部可见团队</option>
              {departments.map((d) => (
                <option key={d.id} value={d.id}>
                  {d.name}（{d.id}）
                </option>
              ))}
            </select>
          </label>
          <label className="field" style={{ marginTop: 0 }}>
            员工姓名 / 工号 / 邮箱
            <input
              placeholder="如：E012 或 张..."
              value={employee}
              onChange={(e) => setEmployee(e.target.value)}
            />
          </label>
          <label className="field" style={{ marginTop: 0 }}>
            关键词（事由 / 商户 / 品名 / 客户）
            <input placeholder="如：杭州 / 白酒 / 酒店" value={q} onChange={(e) => setQ(e.target.value)} />
          </label>
        </div>

        <div className="grid-3">
          <label className="field">
            单据状态
            <select
              value={status}
              onChange={(e) => {
                setStatus(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">全部状态</option>
              {Object.entries(STATUS_LABELS).map(([k, label]) => (
                <option key={k} value={k}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            风控风险等级
            <select
              value={risk}
              onChange={(e) => {
                setRisk(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">全部风险</option>
              <option value="high">高风险</option>
              <option value="medium">中风险</option>
              <option value="low">低风险</option>
            </select>
          </label>
          <label className="field">
            报销渠道
            <select
              value={channel}
              onChange={(e) => {
                setChannel(e.target.value);
                setOffset(0);
              }}
            >
              <option value="">全部渠道</option>
              <option value="FORM">企业表单</option>
              <option value="INTAKE">个人账本上报</option>
            </select>
          </label>
        </div>

        <div className="grid-3">
          <label className="field">
            消费月份（YYYY-MM）
            <input placeholder="2026-03" value={month} onChange={(e) => setMonth(e.target.value)} />
          </label>
          <label className="field">
            消费日期起（YYYY-MM-DD）
            <input placeholder="2026-03-01" value={since} onChange={(e) => setSince(e.target.value)} />
          </label>
          <label className="field">
            消费日期止（YYYY-MM-DD）
            <input placeholder="2026-03-31" value={until} onChange={(e) => setUntil(e.target.value)} />
          </label>
        </div>

        <div className="grid-2">
          <label className="field">
            最小金额（元）
            <input placeholder="0.00" value={minAmount} onChange={(e) => setMinAmount(e.target.value)} />
          </label>
          <label className="field">
            最大金额（元）
            <input placeholder="5000.00" value={maxAmount} onChange={(e) => setMaxAmount(e.target.value)} />
          </label>
        </div>

        <div className="btn-row">
          <button
            type="button"
            className="btn"
            disabled={loading}
            onClick={() => {
              setOffset(0);
              void runSearch();
            }}
          >
            <Search size={15} /> {loading ? "检索中…" : "执行组合检索"}
          </button>
          <button type="button" className="btn secondary" onClick={resetFilters}>
            <RotateCcw size={15} /> 重置条件
          </button>
        </div>
      </div>

      {error && <div className="error-box">{error}</div>}

      <div className="card">
        <table>
          <thead>
            <tr>
              <th>员工 / 团队</th>
              <th>事由与标签</th>
              <th>金额</th>
              <th>状态 / 风险</th>
              <th>渠道</th>
              <th>详情</th>
            </tr>
          </thead>
          <tbody>
            {rows.length === 0 ? (
              <tr>
                <td colSpan={6} className="muted">
                  当前权限与筛选条件下没有匹配报单。
                </td>
              </tr>
            ) : (
              rows.map((row) => (
                <tr key={row.id}>
                  <td>
                    <strong>{row.employee_id}</strong> {row.employee_name || ""}
                    <div className="muted">{row.department_name || "-"}</div>
                  </td>
                  <td>
                    <div>{row.reason}</div>
                    <div className="pill-row" style={{ marginTop: 4 }}>
                      {(row.reason_tags || []).map((t) => (
                        <span key={t} className="pill muted">
                          {t}
                        </span>
                      ))}
                      {row.no_invoice && <span className="pill warn">无票</span>}
                    </div>
                  </td>
                  <td>
                    <strong>¥ {row.total}</strong>
                    <div className="muted">v{row.version}</div>
                  </td>
                  <td>
                    <div className="pill-row">
                      <StatusPill status={row.status} />
                      <RiskPill risk={row.risk} />
                    </div>
                  </td>
                  <td className="muted">{row.channel === "INTAKE" ? "个人端" : "企业表单"}</td>
                  <td>
                    <button
                      type="button"
                      className="btn secondary sm"
                      onClick={() => onOpenDetail(row.id)}
                    >
                      <Eye size={14} /> 查看
                    </button>
                  </td>
                </tr>
              ))
            )}
          </tbody>
        </table>

        {total > PAGE_SIZE && (
          <div className="pager">
            <button
              type="button"
              className="btn secondary sm"
              disabled={offset === 0}
              onClick={() => setOffset(Math.max(0, offset - PAGE_SIZE))}
            >
              上一页
            </button>
            <span className="muted">
              第 {Math.floor(offset / PAGE_SIZE) + 1} 页 / 共 {Math.ceil(total / PAGE_SIZE)} 页（{total} 条）
            </span>
            <button
              type="button"
              className="btn secondary sm"
              disabled={offset + PAGE_SIZE >= total}
              onClick={() => setOffset(offset + PAGE_SIZE)}
            >
              下一页
            </button>
          </div>
        )}
      </div>
    </div>
  );
}
