import { useCallback, useEffect, useState } from "react";
import { Lock, Pencil, Plus, RefreshCw } from "lucide-react";
import { apiFetch } from "../api/client";
import type { LedgerItem } from "../types";

interface Props {
  onEdit: (item: LedgerItem) => void;
  onAddNew: () => void;
}

export function LedgerPage({ onEdit, onAddNew }: Props) {
  const [items, setItems] = useState<LedgerItem[]>([]);
  const [filter, setFilter] = useState<"all" | "reportable" | "private">("all");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      setItems(await apiFetch<LedgerItem[]>("/api/ledger?limit=200&offset=0"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取账本失败");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const reportableItems = items.filter((i) => i.reportable);
  const privateItems = items.filter((i) => i.category === "生活");
  const totalYuan = items.reduce((s, i) => s + (Number(i.amount) || 0), 0);
  const reportableYuan = reportableItems.reduce((s, i) => s + (Number(i.amount) || 0), 0);

  const visible =
    filter === "reportable"
      ? reportableItems
      : filter === "private"
      ? privateItems
      : items;

  return (
    <div>
      <div className="hero-card">
        <div className="row-between">
          <span>账本总览（私人数据仅存个人库）</span>
          <button
            type="button"
            className="btn secondary mini"
            style={{ background: "rgba(255,255,255,0.16)", color: "#fff", border: 0 }}
            onClick={() => void load()}
          >
            <RefreshCw size={13} /> 刷新
          </button>
        </div>
        <div className="hero-grid">
          <div className="hero-stat">
            <small>账本总金额</small>
            <strong>¥ {totalYuan.toFixed(2)}</strong>
          </div>
          <div className="hero-stat">
            <small>可上报因公</small>
            <strong>¥ {reportableYuan.toFixed(2)}</strong>
          </div>
          <div className="hero-stat">
            <small>私人生活隔离</small>
            <strong>{privateItems.length} 笔</strong>
          </div>
        </div>
      </div>

      <div className="row-between" style={{ marginTop: 12 }}>
        <div className="tabs" style={{ marginTop: 0 }}>
          {[
            { id: "all", label: `全部 (${items.length})` },
            { id: "reportable", label: `可上报 (${reportableItems.length})` },
            { id: "private", label: `私人 (${privateItems.length})` },
          ].map((tab) => (
            <button
              key={tab.id}
              type="button"
              className={`chip ${filter === tab.id ? "on" : ""}`}
              onClick={() => setFilter(tab.id as "all" | "reportable" | "private")}
            >
              {tab.label}
            </button>
          ))}
        </div>
        <button type="button" className="btn mini" onClick={onAddNew}>
          <Plus size={14} /> 记一笔
        </button>
      </div>

      {error && <div className="error-box">{error}</div>}
      {loading && <p className="muted">读取中…</p>}
      {!loading && visible.length === 0 && (
        <div className="card muted">当前分类下还没有消费记录。</div>
      )}

      {visible.map((item) => (
        <div key={item.id} className="card">
          <div className="row-between">
            <div>
              <span className={`pill ${item.trust === "L3" ? "warn" : ""}`}>{item.trust}</span>
              <span className="pill">{item.source_label}</span>
              {item.locked && (
                <span className="pill bad">
                  <Lock size={11} /> 已锁定
                </span>
              )}
              {item.no_invoice && <span className="pill warn">无票</span>}
            </div>
            <strong>¥ {item.amount}</strong>
          </div>
          <div style={{ marginTop: 8, fontWeight: 500 }}>
            {item.spent_date} · {item.category} · {item.merchant || "未填商户"}
          </div>
          {item.note && (
            <div className="muted" style={{ marginTop: 4 }}>
              {item.note}
            </div>
          )}
          {item.attachment_filename && (
            <div className="muted" style={{ marginTop: 4 }}>
              已附凭证：{item.attachment_filename}
            </div>
          )}
          {!item.locked && (
            <button type="button" className="btn secondary" onClick={() => onEdit(item)}>
              <Pencil size={14} /> 修改条目
            </button>
          )}
        </div>
      ))}
    </div>
  );
}
