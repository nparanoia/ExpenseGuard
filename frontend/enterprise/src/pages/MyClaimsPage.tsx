import { useCallback, useEffect, useState } from "react";
import { Plus, RefreshCw } from "lucide-react";
import { apiFetchWithTotal } from "../api/client";
import { RiskPill, StatusPill } from "../components/Badges";
import type { Claim } from "../types";

interface Props {
  onOpenDetail: (claimId: string) => void;
  onNewClaim: () => void;
}

const PAGE_SIZE = 20;

export function MyClaimsPage({ onOpenDetail, onNewClaim }: Props) {
  const [claims, setClaims] = useState<Claim[]>([]);
  const [total, setTotal] = useState(0);
  const [offset, setOffset] = useState(0);
  const [statusFilter, setStatusFilter] = useState("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const res = await apiFetchWithTotal<Claim[]>(`/api/claims?limit=${PAGE_SIZE}&offset=${offset}`);
      setClaims(res.items);
      setTotal(res.total);
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载报销单失败");
    } finally {
      setLoading(false);
    }
  }, [offset]);

  useEffect(() => {
    void load();
  }, [load]);

  const visible = statusFilter === "all" ? claims : claims.filter((c) => c.status === statusFilter);
  const totalAmount = claims.reduce((sum, c) => sum + (Number(c.total) || 0), 0);
  const pendingCount = claims.filter((c) => ["checking", "need_info", "mgr_review", "fin_review"].includes(c.status)).length;

  return (
    <div>
      <div className="page-header">
        <h2>我的报销</h2>
        <div className="btn-row" style={{ marginTop: 0 }}>
          <button type="button" className="btn secondary" onClick={() => void load()} disabled={loading}>
            <RefreshCw size={15} /> 刷新
          </button>
          <button type="button" className="btn" onClick={onNewClaim}>
            <Plus size={15} /> 新建报销
          </button>
        </div>
      </div>

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">单据总数</div>
          <div className="kpi-value">{total}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">当前页流转中</div>
          <div className="kpi-value">{pendingCount}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">当前页申报总额</div>
          <div className="kpi-value">¥ {totalAmount.toFixed(2)}</div>
        </div>
      </div>

      <div className="demo-grid" style={{ marginBottom: 14 }}>
        {[
          { id: "all", label: "全部" },
          { id: "checking", label: "检查中" },
          { id: "need_info", label: "待补充" },
          { id: "mgr_review", label: "待审批" },
          { id: "rejected", label: "已驳回" },
          { id: "approved", label: "已通过" },
        ].map((f) => (
          <button
            key={f.id}
            type="button"
            className={`chip ${statusFilter === f.id ? "active" : ""}`}
            onClick={() => setStatusFilter(f.id)}
          >
            {f.label}
          </button>
        ))}
      </div>

      {error && <div className="error-box">{error}</div>}
      {loading && <p className="muted">正在加载单据…</p>}
      {!loading && visible.length === 0 && (
        <div className="card muted">当前筛选条件下没有报销单。点击右上角“新建报销”可发起申报。</div>
      )}

      {visible.map((claim) => (
        <button key={claim.id} type="button" className="claim-item" onClick={() => onOpenDetail(claim.id)}>
          <div className="claim-item-top">
            <div className="pill-row">
              <StatusPill status={claim.status} />
              <RiskPill risk={claim.risk} />
              {claim.no_invoice && <span className="pill warn">需确认业务知情</span>}
              {claim.fast_path && <span className="pill info">快速通道</span>}
              <strong style={{ marginLeft: 4 }}>{claim.reason}</strong>
            </div>
            <strong>¥ {claim.total}</strong>
          </div>
          <div className="muted" style={{ marginTop: 6 }}>
            版本 v{claim.version} · {claim.channel === "INTAKE" ? "个人账本上报" : "企业表单"} · {claim.summary}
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
  );
}
