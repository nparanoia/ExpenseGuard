import { useCallback, useEffect, useState } from "react";
import { Play, RefreshCw, ShieldAlert } from "lucide-react";
import { apiFetch } from "../api/client";
import { MarkdownText } from "../components/MarkdownText";
import type { BatchAuditReport, SpendSummary } from "../types";

interface Props {
  onOpenDetail: (claimId: string) => void;
}

const SLICE_STATUS_LABELS: Record<string, string> = {
  completed: "已完成",
  fallback: "离线规则分析",
  degraded: "单分片降级兜底",
};

export function BatchAuditPage({ onOpenDetail }: Props) {
  const [reports, setReports] = useState<BatchAuditReport[]>([]);
  const [selected, setSelected] = useState<BatchAuditReport | null>(null);
  const [month, setMonth] = useState("");
  const [months, setMonths] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const loadReports = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const list = await apiFetch<BatchAuditReport[]>("/api/audit/batch-runs");
      setReports(list);
      setSelected((prev) => (prev ? list.find((item) => item.id === prev.id) || list[0] || null : list[0] || null));
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载离线审计报告失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadReports();
    apiFetch<SpendSummary>("/api/finance/summary")
      .then((res) => setMonths(res.available_months || []))
      .catch(() => setMonths([]));
  }, [loadReports]);

  async function handleRunAudit() {
    setBusy(true);
    setError("");
    try {
      const created = await apiFetch<BatchAuditReport>("/api/audit/batch-runs", {
        method: "POST",
        body: JSON.stringify({ month }),
      });
      setReports((prev) => [created, ...prev]);
      setSelected(created);
    } catch (err) {
      setError(err instanceof Error ? err.message : "触发 T+1 批量审计失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <div className="page-header">
        <div>
          <h2 style={{ marginBottom: 4 }}>T+1 离线批量审计（Multi-Agent 并行协同）</h2>
          <span className="muted">
            确定性预聚合 → 按部门与跨人同商户并行子 Agent 排查 → 汇总去重与库内金额防幻觉重算
          </span>
        </div>
        <div className="btn-row" style={{ margin: 0 }}>
          <select value={month} onChange={(e) => setMonth(e.target.value)} style={{ width: 140 }}>
            <option value="">全部月份</option>
            {months.map((m) => (
              <option key={m} value={m}>
                {m}
              </option>
            ))}
          </select>
          <button type="button" className="btn" disabled={busy} onClick={() => void handleRunAudit()}>
            <Play size={14} /> {busy ? "并行扫描中…" : "触发离线批量审计"}
          </button>
          <button type="button" className="btn secondary" disabled={loading} onClick={() => void loadReports()}>
            <RefreshCw size={14} /> 刷新
          </button>
        </div>
      </div>

      {error && <div className="error-box">{error}</div>}

      <div className="grid-2" style={{ alignItems: "start" }}>
        <div className="card">
          <h3 style={{ marginTop: 0 }}>历史审计批次（{reports.length}）</h3>
          {reports.length === 0 ? (
            <p className="muted">尚未运行过批量审计，点击右上角即可触发一次并行扫描。</p>
          ) : (
            <div style={{ display: "grid", gap: 8 }}>
              {reports.map((rep) => (
                <button
                  key={rep.id}
                  type="button"
                  className={`claim-item ${selected?.id === rep.id ? "active" : ""}`}
                  style={{
                    borderColor: selected?.id === rep.id ? "var(--brand)" : undefined,
                    background: selected?.id === rep.id ? "var(--brand-soft)" : undefined,
                  }}
                  onClick={() => setSelected(rep)}
                >
                  <div className="claim-item-top">
                    <strong>{rep.month || "全周期"} · {rep.findings_count} 条线索</strong>
                    <span className={`pill ${rep.status === "partial" ? "warn" : "info"}`}>
                      {rep.status === "partial" ? "部分降级" : "已完成"}
                    </span>
                  </div>
                  <div className="muted" style={{ marginTop: 4 }}>
                    {rep.departments_scanned} 部门 · {rep.claims_scanned} 笔单据 · {rep.created_at.slice(0, 19).replace("T", " ")}
                  </div>
                </button>
              ))}
            </div>
          )}
        </div>

        <div className="card">
          {!selected ? (
            <p className="muted">选择左侧批次查看并行切片执行明细与已核实线索。</p>
          ) : (
            <div>
              <div className="claim-item-top">
                <h3 style={{ margin: 0, display: "flex", alignItems: "center", gap: 6 }}>
                  <ShieldAlert size={17} /> 审计总览（{selected.month || "全周期"}）
                </h3>
                <span className="muted">触发人：{selected.triggered_by}</span>
              </div>
              <div style={{ marginTop: 10 }}>
                <MarkdownText text={selected.summary} />
              </div>

              <h4>并行分片子 Agent 状态（{selected.slices.length} 个分片）</h4>
              <div className="demo-grid" style={{ marginBottom: 12 }}>
                {selected.slices.map((s) => (
                  <div key={s.slice_id} className="tl-item" style={{ padding: "8px 10px" }}>
                    <div className="tl-head">
                      <strong>{s.label}</strong>
                      <span className={`pill ${s.status === "degraded" ? "warn" : "muted"}`}>
                        {SLICE_STATUS_LABELS[s.status] || s.status}
                      </span>
                    </div>
                    <div className="muted" style={{ fontSize: "0.82rem", marginTop: 4 }}>
                      覆盖 {s.claim_count} 单 · ¥{s.total} · 发现 {s.findings_count} 条 · {s.latency_ms} ms
                    </div>
                  </div>
                ))}
              </div>

              <h4>已核实审计线索（按严重度与库内实算金额排序）</h4>
              {selected.findings.length === 0 ? (
                <p className="muted">本次未发现高危聚类线索。</p>
              ) : (
                <div style={{ display: "grid", gap: 10 }}>
                  {selected.findings.map((f, idx) => (
                    <div key={idx} className="tl-item">
                      <div className="tl-head">
                        <span>
                          <span
                            className={`pill ${
                              f.severity === "high" ? "danger" : f.severity === "medium" ? "warn" : "info"
                            }`}
                            style={{ marginRight: 6 }}
                          >
                            {f.severity === "high" ? "高" : f.severity === "medium" ? "中" : "低"}
                          </span>
                          <strong>{f.title}</strong>
                        </span>
                        <strong>涉案 ¥ {f.involved_amount}</strong>
                      </div>
                      <div className="tl-body muted" style={{ marginTop: 4 }}>
                        <MarkdownText text={f.description} />
                      </div>
                      <div className="pill-row" style={{ marginTop: 8 }}>
                        {f.claim_ids.map((cid) => (
                          <button
                            key={cid}
                            type="button"
                            className="btn secondary sm"
                            onClick={() => onOpenDetail(cid)}
                          >
                            查看单据 {cid.slice(0, 8)}…
                          </button>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>
          )}
        </div>
      </div>
    </div>
  );
}
