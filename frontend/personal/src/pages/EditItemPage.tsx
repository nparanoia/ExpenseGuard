import { useEffect, useState, type FormEvent } from "react";
import { FileUp, DownloadCloud, Save } from "lucide-react";
import { apiFetch, fileToBase64 } from "../api/client";
import { CATEGORIES } from "../types";
import type { ImportSource, LedgerItem } from "../types";

interface Props {
  editing: LedgerItem | null;
  onSaved: () => void;
}

export function EditItemPage({ editing, onSaved }: Props) {
  const [mode, setMode] = useState<"manual" | "ocr" | "import">("manual");
  const [amount, setAmount] = useState(editing?.amount || "");
  const [spentDate, setSpentDate] = useState(editing?.spent_date || "2026-03-18");
  const [category, setCategory] = useState(editing?.category || "餐饮");
  const [merchant, setMerchant] = useState(editing?.merchant || "");
  const [city, setCity] = useState(editing?.city || "上海");
  const [note, setNote] = useState(editing?.note || "");
  const [invoiceCode, setInvoiceCode] = useState(editing?.invoice_code || "");
  const [invoiceNumber, setInvoiceNumber] = useState(editing?.invoice_number || "");
  const [itemName, setItemName] = useState(editing?.item_name || "");
  const [source, setSource] = useState(editing?.source || "manual");
  const [attachment, setAttachment] = useState(editing?.attachment || "");
  const [attachmentFilename, setAttachmentFilename] = useState(editing?.attachment_filename || "");
  const [noInvoice, setNoInvoice] = useState(Boolean(editing?.no_invoice));
  const [explanation, setExplanation] = useState(editing?.explanation || "");

  const [importSources, setImportSources] = useState<ImportSource[]>([]);
  const [selectedFile, setSelectedFile] = useState<File | null>(null);
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (mode === "import" && importSources.length === 0) {
      apiFetch<ImportSource[]>("/api/imports")
        .then(setImportSources)
        .catch((err) => setError(err instanceof Error ? err.message : "加载导入源失败"));
    }
  }, [mode, importSources.length]);

  async function handleSave(event: FormEvent) {
    event.preventDefault();
    setError("");
    setBusy(true);
    try {
      const payload = {
        amount,
        spent_date: spentDate,
        category,
        merchant,
        city,
        note,
        invoice_code: invoiceCode,
        invoice_number: invoiceNumber,
        item_name: itemName || category,
        source,
        attachment,
        attachment_filename: attachmentFilename,
        no_invoice: noInvoice,
        explanation,
      };
      if (editing) {
        await apiFetch(`/api/ledger/${editing.id}`, { method: "PUT", body: JSON.stringify(payload) });
      } else {
        await apiFetch("/api/ledger", { method: "POST", body: JSON.stringify(payload) });
      }
      onSaved();
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存账本失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleUploadVoucher() {
    if (!selectedFile) {
      setError("请先选择电子发票（XML / PDF / 图片）");
      return;
    }
    setError("");
    setMsg("");
    setBusy(true);
    try {
      const content_base64 = await fileToBase64(selectedFile);
      const res = await apiFetch<{
        attachment: string;
        filename: string;
        message: string;
        fields?: Record<string, string>;
      }>("/api/ledger/recognize", {
        method: "POST",
        body: JSON.stringify({ filename: selectedFile.name, content_base64 }),
      });
      const fields = res.fields || {};
      if (fields.amount) setAmount(fields.amount);
      if (fields.spent_date) setSpentDate(fields.spent_date);
      if (fields.merchant) setMerchant(fields.merchant);
      if (fields.invoice_code) setInvoiceCode(fields.invoice_code);
      if (fields.invoice_number) setInvoiceNumber(fields.invoice_number);
      if (fields.item_name) setItemName(fields.item_name);
      if (fields.travel_route && !note) setNote(`行程：${fields.travel_route}`);
      setSource("ocr");
      setAttachment(res.attachment);
      setAttachmentFilename(res.filename || selectedFile.name);
      setMsg(res.message);
      setMode("manual");
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取文件失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleImport(sourceKey: string) {
    setError("");
    setMsg("");
    setBusy(true);
    try {
      const created = await apiFetch<LedgerItem[]>("/api/imports", {
        method: "POST",
        body: JSON.stringify({ source: sourceKey, confirm: true }),
      });
      setMsg(created.length ? `已导入 ${created.length} 条标准 L1 凭证消费。` : "该来源夹具已在账本中。");
    } catch (err) {
      setError(err instanceof Error ? err.message : "导入失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      <div className="tabs">
        <button
          type="button"
          className={`chip ${mode === "manual" ? "on" : ""}`}
          onClick={() => setMode("manual")}
        >
          手填明细
        </button>
        <button
          type="button"
          className={`chip ${mode === "ocr" ? "on" : ""}`}
          onClick={() => setMode("ocr")}
        >
          上传电子票据
        </button>
        {!editing && (
          <button
            type="button"
            className={`chip ${mode === "import" ? "on" : ""}`}
            onClick={() => setMode("import")}
          >
            导入L1夹具
          </button>
        )}
      </div>

      {error && <div className="error-box">{error}</div>}
      {msg && <div className="info-box">{msg}</div>}

      {mode === "manual" && (
        <form className="card" onSubmit={handleSave}>
          <label className="field" style={{ marginTop: 0 }}>
            金额（元）
            <input value={amount} onChange={(e) => setAmount(e.target.value)} placeholder="80.00" />
          </label>
          <label className="field">
            消费日期
            <input value={spentDate} onChange={(e) => setSpentDate(e.target.value)} />
          </label>
          <label className="field">
            类别（选“生活”将与公司严格隔离）
            <select value={category} onChange={(e) => setCategory(e.target.value)}>
              {CATEGORIES.map((c) => (
                <option key={c} value={c}>
                  {c}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            商户
            <input value={merchant} onChange={(e) => setMerchant(e.target.value)} />
          </label>
          <label className="field">
            消费城市
            <input value={city} onChange={(e) => setCity(e.target.value)} />
          </label>
          <label className="field">
            说明
            <input value={note} onChange={(e) => setNote(e.target.value)} />
          </label>
          <label className="field">
            发票代码
            <input value={invoiceCode} onChange={(e) => setInvoiceCode(e.target.value)} />
          </label>
          <label className="field">
            发票号码
            <input value={invoiceNumber} onChange={(e) => setInvoiceNumber(e.target.value)} />
          </label>
          <label className="field">
            开票品名（选填）
            <input value={itemName} onChange={(e) => setItemName(e.target.value)} />
          </label>
          <label className="field">
            <span style={{ display: "inline-flex", alignItems: "center", gap: 6 }}>
              <input
                type="checkbox"
                style={{ width: "auto", margin: 0 }}
                checked={noInvoice}
                onChange={(e) => setNoInvoice(e.target.checked)}
              />
              无票特批
            </span>
            <input
              placeholder="无票说明（若无发票则必填）"
              value={explanation}
              onChange={(e) => setExplanation(e.target.value)}
            />
          </label>
          <p className="muted" style={{ marginTop: 10 }}>
            {attachment
              ? `已关联电子凭证：${attachmentFilename || attachment}（上报时将直传企业端做零信任验真）`
              : "未上传电子文件时，企业端默认按 L3 可信等级处理。"}
          </p>
          <button className="btn" type="submit" disabled={busy}>
            <Save size={15} /> {editing ? "保存修改" : "记入个人账本"}
          </button>
        </form>
      )}

      {mode === "ocr" && (
        <div className="card">
          <p className="muted" style={{ marginTop: 0 }}>
            上传官方数电发票 XML、OFD、PDF 或发票图片。结构化与文本层凭证将自动回填票面字段，原件随上报传至企业端独立核定 L1/L2 等级。
          </p>
          <label className="field">
            选择电子凭证
            <input
              type="file"
              accept=".xml,.ofd,.pdf,.png,.jpg,.jpeg"
              onChange={(e) => setSelectedFile(e.target.files?.[0] || null)}
            />
          </label>
          <button className="btn" type="button" disabled={busy} onClick={() => void handleUploadVoucher()}>
            <FileUp size={15} /> {busy ? "上传中…" : "保存文件并返回确认字段"}
          </button>
        </div>
      )}

      {mode === "import" && (
        <div className="card">
          <p className="muted" style={{ marginTop: 0 }}>
            导入平台演示夹具（数电归集 / 企业支付 / 商旅订单），导入后自动具备 L1 可信凭证属性。
          </p>
          {importSources.map((src) => (
            <button
              key={src.source}
              type="button"
              className="btn secondary"
              disabled={busy}
              onClick={() => void handleImport(src.source)}
            >
              <DownloadCloud size={15} /> 导入 {src.label}
            </button>
          ))}
        </div>
      )}
    </div>
  );
}
