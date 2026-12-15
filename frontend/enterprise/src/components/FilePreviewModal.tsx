import { useEffect, useState } from "react";
import { Download, X } from "lucide-react";
import { fetchFileBlob } from "../api/client";

interface Props {
  fileId: string;
  filename?: string;
  onClose: () => void;
}

export function FilePreviewModal({ fileId, filename, onClose }: Props) {
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [blobUrl, setBlobUrl] = useState("");
  const [contentType, setContentType] = useState("");
  const [textPreview, setTextPreview] = useState("");

  useEffect(() => {
    let cancelled = false;
    let objectUrl = "";
    setLoading(true);
    setError("");
    fetchFileBlob(fileId)
      .then(async ({ blob, contentType: ct }) => {
        if (cancelled) return;
        objectUrl = URL.createObjectURL(blob);
        setBlobUrl(objectUrl);
        setContentType(ct);
        if (ct.includes("xml") || ct.startsWith("text/")) {
          const text = await blob.text();
          if (!cancelled) setTextPreview(text);
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) setError(err instanceof Error ? err.message : "附件读取失败");
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });

    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [fileId]);

  return (
    <div className="modal-backdrop" onClick={onClose}>
      <div className="modal-card" onClick={(e) => e.stopPropagation()}>
        <div className="page-header" style={{ marginBottom: 12 }}>
          <h3 style={{ margin: 0 }}>凭证预览：{filename || fileId}</h3>
          <button type="button" className="btn secondary sm" onClick={onClose}>
            <X size={15} /> 关闭
          </button>
        </div>
        {loading && <p className="muted">正在从安全存储验证 SHA-256 并加载文件…</p>}
        {error && <div className="error-box">{error}</div>}
        {!loading && !error && contentType.startsWith("image/") && blobUrl && (
          <img
            src={blobUrl}
            alt={filename || "voucher"}
            style={{ maxWidth: "100%", borderRadius: 10, border: "1px solid var(--line)" }}
          />
        )}
        {!loading && !error && (contentType.includes("xml") || contentType.startsWith("text/")) && (
          <pre
            style={{
              background: "#f6faf8",
              border: "1px solid var(--line)",
              borderRadius: 10,
              padding: 12,
              overflow: "auto",
              maxHeight: 420,
              fontSize: "0.82rem",
            }}
          >
            {textPreview}
          </pre>
        )}
        {!loading && !error && contentType === "application/pdf" && blobUrl && (
          <iframe
            src={blobUrl}
            title="PDF Preview"
            style={{ width: "100%", height: 460, border: "1px solid var(--line)", borderRadius: 10 }}
          />
        )}
        {!loading && !error && blobUrl && (
          <div className="btn-row">
            <a className="btn secondary" href={blobUrl} download={filename || `${fileId}.bin`}>
              <Download size={15} /> 下载原件
            </a>
          </div>
        )}
      </div>
    </div>
  );
}
