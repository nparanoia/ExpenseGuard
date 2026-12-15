import { ShieldAlert, ShieldCheck, ShieldQuestion } from "lucide-react";
import { RISK_LABELS, STATUS_LABELS } from "../types";

export function StatusPill({ status }: { status: string }) {
  const cls =
    status === "rejected"
      ? "pill bad"
      : status === "need_info" || status === "checking"
      ? "pill warn"
      : status === "mgr_review" || status === "fin_review"
      ? "pill info"
      : status === "draft"
      ? "pill muted"
      : "pill";
  return <span className={cls}>{STATUS_LABELS[status] || status}</span>;
}

export function RiskPill({ risk }: { risk: string | null }) {
  if (!risk) return null;
  const cls = risk === "high" ? "pill bad" : risk === "medium" ? "pill warn" : "pill";
  return <span className={cls}>{RISK_LABELS[risk] || risk}</span>;
}

export function TrustPill({ trust }: { trust?: string }) {
  const lvl = trust || "L3";
  if (lvl === "L1") {
    return (
      <span className="pill">
        <ShieldCheck size={13} /> L1 电子直连/XML
      </span>
    );
  }
  if (lvl === "L2") {
    return (
      <span className="pill info">
        <ShieldQuestion size={13} /> L2 票面图像/PDF
      </span>
    );
  }
  return (
    <span className="pill warn">
      <ShieldAlert size={13} /> L3 手填/说明
    </span>
  );
}
