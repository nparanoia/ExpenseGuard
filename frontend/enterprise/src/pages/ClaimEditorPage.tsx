import { useEffect, useState } from "react";
import { FileUp, Plus, SearchCheck, Send, Save, Trash2 } from "lucide-react";
import { apiFetch, fileToBase64 } from "../api/client";
import { CATEGORIES, REASON_TAGS, STATUS_LABELS } from "../types";
import type { Claim, LineFormInput, QuotaInfo } from "../types";

interface Props {
  editingClaim: Claim | null;
  onSaved: (claimId: string, isChecking: boolean) => void;
  onCancel: () => void;
}

function makeEmptyLine(): LineFormInput {
  return {
    amount: "80.00",
    spent_date: "2026-03-18",
    category: "餐饮",
    quantity: 1,
    merchant: "",
    city: "上海",
    invoice_code: "",
    invoice_number: "",
    item_name: "餐饮服务",
    no_invoice: false,
    explanation: "",
    description: "",
    file_id: "",
  };
}

export function ClaimEditorPage({ editingClaim, onSaved, onCancel }: Props) {
  const [reason, setReason] = useState(editingClaim ? editingClaim.reason : "上海工作餐");
  const [reasonTags, setReasonTags] = useState<string[]>(editingClaim?.reason_tags || []);
  const [clientName, setClientName] = useState(editingClaim?.client_name || "");
  const [reasonNote, setReasonNote] = useState(editingClaim?.reason_note || "");
  const [lines, setLines] = useState<LineFormInput[]>(() =>
    editingClaim
      ? editingClaim.lines.map((line) => ({
          amount: line.amount,
          spent_date: line.spent_date,
          category: line.category,
          quantity: line.quantity || 1,
          merchant: line.merchant || "",
          city: line.city || "上海",
          invoice_code: line.primary_voucher?.invoice_code || "",
          invoice_number: line.primary_voucher?.invoice_number || "",
          item_name: line.primary_voucher?.item_name || "",
          no_invoice: Boolean(line.no_invoice),
          explanation: line.explanation || "",
          description: line.description || "",
          file_id: line.primary_voucher?.file_id || "",
        }))
      : [makeEmptyLine()]
  );
  const [quota, setQuota] = useState<QuotaInfo | null>(null);
  const [previewMsg, setPreviewMsg] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    apiFetch<QuotaInfo>("/api/quota")
      .then(setQuota)
      .catch(() => setQuota(null));
  }, []);

  function toggleTag(tag: string) {
    setReasonTags((prev) => (prev.includes(tag) ? prev.filter((item) => item !== tag) : [...prev, tag]));
  }

  function updateLine<K extends keyof LineFormInput>(idx: number, key: K, val: LineFormInput[K]) {
    setLines((prev) => prev.map((row, i) => (i === idx ? { ...row, [key]: val } : row)));
  }

  async function handleFileUpload(idx: number, file: File | undefined) {
    if (!file) return;
    setError("");
    setBusy(true);
    try {
      const content_base64 = await fileToBase64(file);
      const saved = await apiFetch<{
        id: string;
        recognized?: Record<string, string>;
      }>("/api/files", {
        method: "POST",
        body: JSON.stringify({ filename: file.name, content_base64 }),
      });
      const rec = saved.recognized || {};
      setLines((prev) =>
        prev.map((row, i) => {
          if (i !== idx) return row;
          const routeDesc = rec.travel_route && !row.description ? `行程：${rec.travel_route}` : row.description;
          return {
            ...row,
            file_id: saved.id,
            amount: rec.amount || row.amount,
            spent_date: rec.spent_date || row.spent_date,
            merchant: rec.merchant || row.merchant,
            invoice_code: rec.invoice_code || row.invoice_code,
            invoice_number: rec.invoice_number || row.invoice_number,
            item_name: rec.item_name || row.item_name,
            description: routeDesc,
          };
        })
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "附件上传失败");
    } finally {
      setBusy(false);
    }
  }

  function buildPayload() {
    return {
      reason,
      reason_tags: reasonTags,
      client_name: clientName,
      reason_note: reasonNote,
      lines,
      claim_id: editingClaim ? editingClaim.id : "",
    };
  }

  async function handlePreview() {
    setError("");
    setPreviewMsg("");
    setBusy(true);
    try {
      const res = await apiFetch<{ status: string; evidence_chain: string[] }>("/api/claims/preview", {
        method: "POST",
        body: JSON.stringify(buildPayload()),
      });
      setPreviewMsg(
        `自检未保存 · 预计提交后状态：${STATUS_LABELS[res.status] || res.status}\n` +
          res.evidence_chain.join("\n")
      );
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交前自检失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveDraft() {
    setError("");
    setBusy(true);
    try {
      const saved = await apiFetch<Claim>("/api/claims/drafts", {
        method: "POST",
        body: JSON.stringify(buildPayload()),
      });
      onSaved(saved.id, false);
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存草稿失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleSubmit() {
    setError("");
    setBusy(true);
    try {
      const path = editingClaim ? `/api/claims/${editingClaim.id}/submit` : "/api/claims";
      const saved = await apiFetch<Claim>(path, {
        method: "POST",
        body: JSON.stringify(buildPayload()),
      });
      onSaved(saved.id, saved.status === "checking");
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交报销单失败");
    } finally {
      setBusy(false);
    }
  }

  const quotaPct =
    quota && Number(quota.annual) > 0
      ? Math.min(100, (Number(quota.used) / Number(quota.annual)) * 100)
      : 0;

  return (
    <div>
      <div className="page-header">
        <h2>{editingClaim ? `修改并重提 · v${editingClaim.version}` : "新建报销单"}</h2>
        {editingClaim && (
          <button type="button" className="btn secondary" onClick={onCancel}>
            取消编辑
          </button>
        )}
      </div>

      {quota && (
        <div className="card">
          <div className="claim-item-top">
            <strong>{quota.year} 自然年无票特批额度（{quota.rank}）</strong>
            <span className="muted">
              单次上限 {quota.single} 元 · 年度剩余 {quota.remaining} / {quota.annual} 元
            </span>
          </div>
          <div className="quota-bar">
            <div style={{ width: `${quotaPct}%` }} />
          </div>
        </div>
      )}

      <div className="card">
        <div className="field" style={{ marginTop: 0 }}>
          事由标签（多选，与手写事由至少填写一项）
          <div className="demo-grid">
            {REASON_TAGS.map((tag) => (
              <button
                key={tag}
                type="button"
                className={`chip ${reasonTags.includes(tag) ? "active" : ""}`}
                onClick={() => toggleTag(tag)}
              >
                {tag}
              </button>
            ))}
          </div>
        </div>

        <div className="grid-2">
          <label className="field">
            事由摘要
            <input value={reason} onChange={(e) => setReason(e.target.value)} />
          </label>
          <label className="field">
            关联客户 / 对象（招待类建议填写）
            <input
              value={clientName}
              placeholder="如：华星软件"
              onChange={(e) => setClientName(e.target.value)}
            />
          </label>
        </div>

        <label className="field">
          补充背景说明（选填）
          <input value={reasonNote} onChange={(e) => setReasonNote(e.target.value)} />
        </label>
      </div>

      {lines.map((line, idx) => (
        <div key={idx} className="card">
          <div className="claim-item-top">
            <strong>费用明细 #{idx + 1}</strong>
            {lines.length > 1 && (
              <button
                type="button"
                className="btn secondary sm"
                onClick={() => setLines((prev) => prev.filter((_, i) => i !== idx))}
              >
                <Trash2 size={14} /> 删除
              </button>
            )}
          </div>

          <div className="grid-3">
            <label className="field">
              金额（元）
              <input value={line.amount} onChange={(e) => updateLine(idx, "amount", e.target.value)} />
            </label>
            <label className="field">
              消费日期
              <input value={line.spent_date} onChange={(e) => updateLine(idx, "spent_date", e.target.value)} />
            </label>
            <label className="field">
              费用类别
              <select value={line.category} onChange={(e) => updateLine(idx, "category", e.target.value)}>
                {CATEGORIES.map((cat) => (
                  <option key={cat} value={cat}>
                    {cat}
                  </option>
                ))}
              </select>
            </label>
          </div>

          <div className="grid-3">
            <label className="field">
              消费城市
              <input value={line.city} onChange={(e) => updateLine(idx, "city", e.target.value)} />
            </label>
            <label className="field">
              商户名称
              <input value={line.merchant} onChange={(e) => updateLine(idx, "merchant", e.target.value)} />
            </label>
            <label className="field">
              发票号码
              <input
                value={line.invoice_number}
                onChange={(e) => updateLine(idx, "invoice_number", e.target.value)}
              />
            </label>
          </div>

          <div className="grid-2">
            <label className="field">
              <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
                <input
                  type="checkbox"
                  style={{ width: "auto", margin: 0 }}
                  checked={line.no_invoice}
                  onChange={(e) => updateLine(idx, "no_invoice", e.target.checked)}
                />
                申请无票特批（L3）
              </span>
              <input
                placeholder="若无发票，请填写具体事由说明"
                value={line.explanation}
                onChange={(e) => updateLine(idx, "explanation", e.target.value)}
              />
            </label>
            <label className="field">
              电子凭证上传（支持国税数电 XML / OFD / PDF / 图片 / 文本）
              <div className="btn-row" style={{ marginTop: 6 }}>
                <label className="btn secondary sm" style={{ cursor: "pointer" }}>
                  <FileUp size={14} /> 选择文件上传
                  <input
                    type="file"
                    accept=".xml,.ofd,.pdf,.png,.jpg,.jpeg,.txt"
                    style={{ display: "none" }}
                    onChange={(e) => void handleFileUpload(idx, e.target.files?.[0])}
                  />
                </label>
                <span className="muted" style={{ alignSelf: "center" }}>
                  {line.file_id ? `已关联文件 ID: ${line.file_id}` : "上传 XML / OFD 可自动提升为 L1 凭证并回填票面"}
                </span>
              </div>
            </label>
          </div>
        </div>
      ))}

      {error && <div className="error-box">{error}</div>}
      {previewMsg && <div className="info-box">{previewMsg}</div>}

      <div className="btn-row">
        <button
          type="button"
          className="btn secondary"
          onClick={() => setLines((prev) => [...prev, makeEmptyLine()])}
        >
          <Plus size={15} /> 增加明细
        </button>
        <button type="button" className="btn secondary" disabled={busy} onClick={() => void handlePreview()}>
          <SearchCheck size={15} /> 提交前自检
        </button>
        <button type="button" className="btn secondary" disabled={busy} onClick={() => void handleSaveDraft()}>
          <Save size={15} /> 保存草稿
        </button>
        <button type="button" className="btn" disabled={busy} onClick={() => void handleSubmit()}>
          <Send size={15} /> {busy ? "处理中…" : "确认提交"}
        </button>
      </div>
    </div>
  );
}
