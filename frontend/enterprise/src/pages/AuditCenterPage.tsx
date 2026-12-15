import { useCallback, useEffect, useState } from "react";
import { RefreshCw, Search } from "lucide-react";
import { apiFetchWithTotal } from "../api/client";
import { RiskPill, StatusPill } from "../components/Badges";
import type { AuditLogRow, Claim } from "../types";

const PAGE_SIZE = 20;

export function AuditCenterPage({
  mode,
  onOpenDetail,
}: {
  mode: "claims" | "logs";
  onOpenDetail: (claimId: string) => void;
}) {
  const [claims, setClaims] = useState<Claim[]>([]);
  const [logs, setLogs] = useState<AuditLogRow[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [objectId, setObjectId] = useState("");
  const [actor, setActor] = useState("");
  const [since, setSince] = useState("");
  const [until, setUntil] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const loadClaims = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await apiFetchWithTotal<Claim[]>(`/api/audit/claims?limit=${PAGE_SIZE}&offset=${offset}`);
      setClaims(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取全部单据失败");
    } finally {
      setLoading(false);
    }
  }, [offset]);

  const loadLogs = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams({ limit: String(PAGE_SIZE), offset: String(offset) });
      if (objectId.trim()) params.set("object_id", objectId.trim());
      if (actor.trim()) params.set("actor", actor.trim());
      if (since.trim()) params.set("since", since.trim());
      if (until.trim()) params.set("until", until.trim());
      const res = await apiFetchWithTotal<AuditLogRow[]>(`/api/audit?${params.toString()}`);
      setLogs(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : "检索审计日志失败");
    } finally {
      setLoading(false);
    }
  }, [offset, objectId, actor, since, until]);

  useEffect(() => {
    setOffset(0);
  }, [mode]);

  useEffect(() => {
    if (mode === "claims") void loadClaims();
    else void loadLogs();
  }, [mode, loadClaims, loadLogs]);

  if (mode === "claims") {
    return (
      <div>
        <div className="page-header">
          <div>
            <h2 style={{ marginBottom: 4 }}>全部单据（审计只读视图）</h2>
            <span className="muted">共 {total} 张单据 · 职责隔离：审计无审批、驳回或撤回权限</span>
          </div>
          <button type="button" className="btn secondary" onClick={() => void loadClaims()} disabled={loading}>
            <RefreshCw size={15} /> 刷新
          </button>
        </div>
        {error && <div className="error-box">{error}</div>}
        {claims.map((claim) => (
          <button key={claim.id} type="button" className="claim-item" onClick={() => onOpenDetail(claim.id)}>
            <div className="claim-item-top">
              <div className="pill-row">
                <StatusPill status={claim.status} />
                <RiskPill risk={claim.risk} />
                <strong>
                  {claim.employee_id} · {claim.reason}
                </strong>
              </div>
              <strong>¥ {claim.total}</strong>
            </div>
            <div className="muted" style={{ marginTop: 6 }}>
              单号 {claim.id.slice(0, 8)}… · 版本 v{claim.version} · {claim.summary}
            </div>
          </button>
        ))}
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
              第 {Math.floor(offset / PAGE_SIZE) + 1} 页 / 共 {Math.ceil(total / PAGE_SIZE)} 页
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
    );
  }

  return (
    <div>
      <div className="page-header">
        <h2>审计日志检索（共 {total} 条）</h2>
      </div>
      {error && <div className="error-box">{error}</div>}
      <div className="card">
        <div className="grid-2">
          <label className="field" style={{ marginTop: 0 }}>
            单据/对象编号
            <input value={objectId} onChange={(e) => setObjectId(e.target.value)} />
          </label>
          <label className="field" style={{ marginTop: 0 }}>
            操作人（工号或管理员邮箱）
            <input placeholder="E012 或 admin@example.com" value={actor} onChange={(e) => setActor(e.target.value)} />
          </label>
        </div>
        <div className="grid-2">
          <label className="field">
            开始日期
            <input placeholder="2026-03-01" value={since} onChange={(e) => setSince(e.target.value)} />
          </label>
          <label className="field">
            结束日期
            <input placeholder="2026-12-31" value={until} onChange={(e) => setUntil(e.target.value)} />
          </label>
        </div>
        <div className="btn-row">
          <button
            type="button"
            className="btn"
            disabled={loading}
            onClick={() => {
              setOffset(0);
              void loadLogs();
            }}
          >
            <Search size={15} /> 检索日志
          </button>
        </div>
      </div>

      <div className="card">
        <table>
          <thead>
            <tr>
              <th>时间</th>
              <th>操作人</th>
              <th>动作</th>
              <th>对象 ID</th>
              <th>状态变更</th>
              <th>渠道</th>
            </tr>
          </thead>
          <tbody>
            {logs.length === 0 ? (
              <tr>
                <td colSpan={6} className="muted">
                  没有匹配的审计记录
                </td>
              </tr>
            ) : (
              logs.map((row) => (
                <tr key={row.id}>
                  <td>{row.created_at}</td>
                  <td>{row.actor}</td>
                  <td>{row.action}</td>
                  <td>{row.object_id.slice(0, 12)}</td>
                  <td>
                    {row.before || "-"} → {row.after || "-"}
                  </td>
                  <td>{row.channel}</td>
                </tr>
              ))
            )}
          </tbody>
        </table>
      </div>
    </div>
  );
}
