import { useCallback, useEffect, useState } from "react";
import { Check, Eye, RefreshCw, X } from "lucide-react";
import { apiFetch, apiFetchWithTotal } from "../api/client";
import { RiskPill, StatusPill } from "../components/Badges";
import type { Claim } from "../types";

interface Props {
  endpoint: string;
  title: string;
  onOpenDetail: (claimId: string) => void;
}

const PAGE_SIZE = 20;

export function ApprovalQueuePage({ endpoint, title, onOpenDetail }: Props) {
  const [claims, setClaims] = useState<Claim[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [reasons, setReasons] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState("");
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await apiFetchWithTotal<Claim[]>(`${endpoint}?limit=${PAGE_SIZE}&offset=${offset}`);
      setClaims(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载审批队列失败");
    } finally {
      setLoading(false);
    }
  }, [endpoint, offset]);

  useEffect(() => {
    setOffset(0);
  }, [endpoint]);

  useEffect(() => {
    void load();
  }, [load]);

  async function decide(claim: Claim, decision: "approve" | "reject") {
    const label = decision === "approve" ? "通过" : "驳回";
    if (!window.confirm(`确认${label}员工 ${claim.employee_id} 的报销单（¥ ${claim.total}）？`)) return;
    setBusyId(claim.id);
    setError("");
    try {
      await apiFetch(`/api/claims/${claim.id}/decision`, {
        method: "POST",
        body: JSON.stringify({
          decision,
          reason: decision === "reject" ? reasons[claim.id] || "" : "",
          version: claim.version,
          confirm: true,
        }),
      });
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : `${label}失败`);
    } finally {
      setBusyId("");
    }
  }

  return (
    <div>
      <div className="page-header">
        <h2>
          {title}（{total}）
        </h2>
        <button type="button" className="btn secondary" onClick={() => void load()} disabled={loading}>
          <RefreshCw size={15} /> 刷新
        </button>
      </div>

      {error && <div className="error-box">{error}</div>}
      {loading && <p className="muted">正在读取审批队列…</p>}
      {!loading && claims.length === 0 && <div className="card muted">当前没有待你审批的报销单。</div>}

      {claims.map((claim) => (
        <div key={claim.id} className="card">
          <div className="claim-item-top">
            <div className="pill-row">
              <StatusPill status={claim.status} />
              <RiskPill risk={claim.risk} />
              {claim.no_invoice && <span className="pill warn">需确认业务知情</span>}
              <strong>
                {claim.employee_id} · {claim.reason}
              </strong>
            </div>
            <strong>¥ {claim.total}</strong>
          </div>
          <p className="muted" style={{ margin: "8px 0" }}>
            版本 v{claim.version} · {claim.summary}
          </p>

          <label className="field" style={{ marginTop: 8 }}>
            驳回原因（驳回时必填）
            <input
              placeholder="如：未提供对应业务拜访证明"
              value={reasons[claim.id] || ""}
              onChange={(e) => setReasons((prev) => ({ ...prev, [claim.id]: e.target.value }))}
            />
          </label>

          <div className="btn-row">
            <button type="button" className="btn secondary" onClick={() => onOpenDetail(claim.id)}>
              <Eye size={15} /> 看证据链详情
            </button>
            <button
              type="button"
              className="btn"
              disabled={busyId === claim.id}
              onClick={() => void decide(claim, "approve")}
            >
              <Check size={15} /> 确认通过
            </button>
            <button
              type="button"
              className="btn warn"
              disabled={busyId === claim.id}
              onClick={() => void decide(claim, "reject")}
            >
              <X size={15} /> 确认驳回
            </button>
          </div>
        </div>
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
