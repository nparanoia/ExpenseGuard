import { useCallback, useEffect, useState } from "react";
import { RefreshCw, RotateCcw } from "lucide-react";
import { apiFetch } from "../api/client";
import { STATUS_LABELS } from "../types";
import type { ReportRecord } from "../types";

export function HistoryPage({ onResume }: { onResume: (reportId: string) => void }) {
  const [rows, setRows] = useState<ReportRecord[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      setRows(await apiFetch<ReportRecord[]>("/api/reports?limit=100&offset=0"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载上报记录失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function refreshOne(reportId: string) {
    setError("");
    try {
      await apiFetch(`/api/reports/${reportId}`);
      await load();
    } catch (err) {
      setError(err instanceof Error ? err.message : "刷新状态失败");
    }
  }

  return (
    <div>
      {error && <div className="error-box">{error}</div>}
      {loading && <p className="muted">读取上报记录中…</p>}
      {!loading && rows.length === 0 && <div className="card muted">还没有上报记录。</div>}

      {rows.map((row) => {
        const canResume = row.status === "draft" || row.status === "rejected";
        return (
          <div key={row.report_id} className="card">
            <div className="row-between">
              <span className={`pill ${row.status === "rejected" ? "bad" : ""}`}>
                {STATUS_LABELS[row.status] || row.status}
              </span>
              <span className="muted">{row.claim_id ? `企业单 ${row.claim_id.slice(0, 8)}…` : ""}</span>
            </div>
            <div style={{ marginTop: 8, fontWeight: 600 }}>{row.reason}</div>
            {row.summary && (
              <p className="muted" style={{ marginBottom: 4 }}>
                {row.summary}
              </p>
            )}
            {row.reject_reason && <div className="error-box">驳回原因：{row.reject_reason}</div>}
            {row.status === "need_info" && (
              <div className="info-box">企业端发起追问，请前往企业风控工作台补充说明（个人端不代答）。</div>
            )}
            <div style={{ display: "flex", gap: 8 }}>
              <button
                type="button"
                className="btn secondary"
                onClick={() => void refreshOne(row.report_id)}
              >
                <RefreshCw size={14} /> {canResume ? "同步状态并解锁" : "刷新状态"}
              </button>
              {canResume && (
                <button type="button" className="btn" onClick={() => onResume(row.report_id)}>
                  <RotateCcw size={14} /> 重新上报
                </button>
              )}
            </div>
          </div>
        );
      })}
    </div>
  );
}
