import { useEffect, useState, type FormEvent } from "react";
import { Send } from "lucide-react";
import { apiFetch } from "../api/client";
import { REASON_TAGS, STATUS_LABELS } from "../types";
import type { LedgerItem } from "../types";

interface Props {
  resumeReportId: string;
  onClearResume: () => void;
}

export function ReportPage({ resumeReportId, onClearResume }: Props) {
  const [items, setItems] = useState<LedgerItem[]>([]);
  const [selectedIds, setSelectedIds] = useState<string[]>([]);
  const [selectedTags, setSelectedTags] = useState<string[]>([]);
  const [reason, setReason] = useState("上海工作餐");
  const [clientName, setClientName] = useState("");
  const [pollingReportId, setPollingReportId] = useState("");
  const [statusMsg, setStatusMsg] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    apiFetch<LedgerItem[]>("/api/ledger?limit=200&offset=0")
      .then((all) => setItems(all.filter((i) => i.reportable)))
      .catch((err) => setError(err instanceof Error ? err.message : "加载可上报条目失败"));
  }, []);

  useEffect(() => {
    if (!pollingReportId) return;
    const activePollTimer = window.setInterval(async () => {
      try {
        const res = await apiFetch<{ status: string }>(`/api/reports/${pollingReportId}`);
        setStatusMsg(`当前企业端状态：${STATUS_LABELS[res.status] || res.status}`);
        if (res.status !== "checking") {
          clearInterval(activePollTimer);
          setPollingReportId("");
        }
      } catch {
        clearInterval(activePollTimer);
        setPollingReportId("");
      }
    }, 1500);

    return () => {
      clearInterval(activePollTimer);
    };
  }, [pollingReportId]);

  function toggleId(id: string) {
    setSelectedIds((prev) => (prev.includes(id) ? prev.filter((x) => x !== id) : [...prev, id]));
  }

  function toggleTag(tag: string) {
    setSelectedTags((prev) => (prev.includes(tag) ? prev.filter((x) => x !== tag) : [...prev, tag]));
  }

  const selectedTotal = items
    .filter((i) => selectedIds.includes(i.id))
    .reduce((sum, i) => sum + (Number(i.amount) || 0), 0);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setError("");
    setStatusMsg("");
    if (selectedIds.length === 0) {
      setError("请至少勾选一条消费记录");
      return;
    }
    setBusy(true);
    try {
      const body = await apiFetch<{
        report_id: string;
        enterprise: { status: string };
      }>("/api/reports", {
        method: "POST",
        body: JSON.stringify({
          item_ids: selectedIds,
          reason,
          reason_tags: selectedTags,
          client_name: clientName,
          resume_report_id: resumeReportId,
        }),
      });
      onClearResume();
      const st = body.enterprise?.status || "";
      setStatusMsg(`上报成功，企业端状态：${STATUS_LABELS[st] || st}`);
      setSelectedIds([]);
      setItems((prev) => prev.filter((i) => !selectedIds.includes(i.id)));
      if (st === "checking") {
        setPollingReportId(body.report_id);
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "上报失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="card" style={{ marginTop: 0 }} onSubmit={handleSubmit}>
      {resumeReportId && (
        <div className="row-between" style={{ marginBottom: 8 }}>
          <span className="pill warn">重提草稿/驳回单：{resumeReportId.slice(0, 8)}…</span>
          <button type="button" className="btn secondary mini" onClick={onClearResume}>
            取消重提
          </button>
        </div>
      )}

      <div className="row-between">
        <strong>选择可上报开销（{items.length} 条）</strong>
        <span className="pill">已选 ¥ {selectedTotal.toFixed(2)}</span>
      </div>

      <div style={{ marginTop: 8 }}>
        {items.length === 0 ? (
          <p className="muted">没有可上报条目（私人“生活”或已锁定条目会自动过滤）。</p>
        ) : (
          items.map((item) => (
            <label
              key={item.id}
              style={{
                display: "flex",
                justifyContent: "space-between",
                alignItems: "center",
                padding: "8px 0",
                borderBottom: "1px solid var(--line)",
              }}
            >
              <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                <input
                  type="checkbox"
                  style={{ width: "auto", margin: 0 }}
                  checked={selectedIds.includes(item.id)}
                  onChange={() => toggleId(item.id)}
                />
                <span>
                  {item.spent_date} · {item.category} · {item.merchant || "未填商户"}
                </span>
              </span>
              <span>
                <span className="pill">{item.trust}</span>
                <strong>¥ {item.amount}</strong>
              </span>
            </label>
          ))
        )}
      </div>

      <div className="field">
        事由标签（多选）
        <div className="tabs">
          {REASON_TAGS.map((tag) => (
            <button
              key={tag}
              type="button"
              className={`chip ${selectedTags.includes(tag) ? "on" : ""}`}
              onClick={() => toggleTag(tag)}
            >
              {tag}
            </button>
          ))}
        </div>
      </div>

      <label className="field">
        报销事由
        <input value={reason} onChange={(e) => setReason(e.target.value)} />
      </label>

      <label className="field">
        关联客户名称（若涉客户招待建议填写）
        <input value={clientName} onChange={(e) => setClientName(e.target.value)} />
      </label>

      {error && <div className="error-box">{error}</div>}
      {statusMsg && <div className="info-box">{statusMsg}</div>}

      <button className="btn" type="submit" disabled={busy || items.length === 0}>
        <Send size={15} /> {busy ? "正在推向企业端…" : "确认上报并同步附件"}
      </button>
    </form>
  );
}
