import { useCallback, useEffect, useState } from "react";
import { ArrowLeft, Eye, History, RotateCcw, Send } from "lucide-react";
import { apiFetch, streamSSE } from "../api/client";
import { RiskPill, StatusPill, TrustPill } from "../components/Badges";
import { EvidenceTimeline } from "../components/EvidenceTimeline";
import { FilePreviewModal } from "../components/FilePreviewModal";
import { STATUS_LABELS } from "../types";
import type { AgentStreamEvent, Claim, ClaimVersion, UserProfile } from "../types";

interface Props {
  claimId: string;
  profile: UserProfile;
  readonly: boolean;
  onBack: () => void;
  onEditClaim: (claim: Claim) => void;
}

const FLOW_STEPS = ["draft", "checking", "mgr_review", "fin_review", "approved", "archived"];

export function ClaimDetailPage({ claimId, profile, readonly, onBack, onEditClaim }: Props) {
  const [claim, setClaim] = useState<Claim | null>(null);
  const [versions, setVersions] = useState<ClaimVersion[]>([]);
  const [liveEvents, setLiveEvents] = useState<AgentStreamEvent[]>([]);
  const [sseActive, setSseActive] = useState(false);
  const [replyText, setReplyText] = useState("");
  const [showTrace, setShowTrace] = useState(false);
  const [previewFile, setPreviewFile] = useState<{ id: string; filename?: string } | null>(null);
  const [loading, setLoading] = useState(true);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  const loadDetail = useCallback(async () => {
    try {
      const [c, v] = await Promise.all([
        apiFetch<Claim>(`/api/claims/${claimId}`),
        apiFetch<ClaimVersion[]>(`/api/claims/${claimId}/versions`).catch(() => []),
      ]);
      setClaim(c);
      setVersions(v);
      setError("");
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取详情失败");
    } finally {
      setLoading(false);
    }
  }, [claimId]);

  useEffect(() => {
    setLoading(true);
    void loadDetail();
  }, [loadDetail]);

  useEffect(() => {
    if (!claim || claim.status !== "checking") {
      setSseActive(false);
      return;
    }
    const controller = new AbortController();
    let fallbackTimer: number | undefined;
    setSseActive(true);
    setLiveEvents([]);

    void streamSSE(
      `/api/claims/${claim.id}/stream`,
      (event, data) => {
        if (event === "heartbeat") return;
        if (event === "snapshot") {
          const snapStatus = typeof data.status === "string" ? data.status : "";
          if (snapStatus && snapStatus !== "checking") {
            void loadDetail();
          }
          return;
        }
        setLiveEvents((prev) => [...prev.slice(-30), { event, data }]);
        if (event === "completed") {
          setSseActive(false);
          void loadDetail();
        }
      },
      controller.signal
    ).catch(() => {
      if (controller.signal.aborted) return;
      setSseActive(false);
      fallbackTimer = window.setInterval(() => {
        void loadDetail();
      }, 3000);
    });

    return () => {
      controller.abort();
      if (fallbackTimer !== undefined) {
        window.clearInterval(fallbackTimer);
      }
    };
  }, [claim?.id, claim?.status, loadDetail]);

  async function handleWithdraw() {
    if (!claim || !window.confirm("确认将报销单撤回至草稿？已占用的发票将同步释放。")) return;
    setBusy(true);
    setError("");
    try {
      await apiFetch(`/api/claims/${claim.id}/withdraw`, {
        method: "POST",
        body: JSON.stringify({ confirm: true }),
      });
      await loadDetail();
    } catch (err) {
      setError(err instanceof Error ? err.message : "撤回失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleReply() {
    if (!claim) return;
    setBusy(true);
    setError("");
    try {
      await apiFetch(`/api/claims/${claim.id}/replies`, {
        method: "POST",
        body: JSON.stringify({ text: replyText, confirm: true }),
      });
      setReplyText("");
      await loadDetail();
    } catch (err) {
      setError(err instanceof Error ? err.message : "提交补充说明失败");
    } finally {
      setBusy(false);
    }
  }

  if (loading && !claim) {
    return <p className="muted">正在读取单据详情…</p>;
  }

  if (!claim) {
    return (
      <div>
        {error && <div className="error-box">{error}</div>}
        <button type="button" className="btn secondary" onClick={onBack}>
          <ArrowLeft size={15} /> 返回
        </button>
      </div>
    );
  }

  const isOwner = Boolean(profile.employee_id && profile.employee_id === claim.employee_id);
  const canWithdraw = ["need_info", "mgr_review"].includes(claim.status) && !readonly && isOwner;
  const canReply = claim.status === "need_info" && !readonly && isOwner;
  const canEdit = ["draft", "rejected"].includes(claim.status) && !readonly && isOwner;
  const stepIndex = FLOW_STEPS.indexOf(claim.status);

  return (
    <div>
      <div className="page-header">
        <div className="pill-row">
          <button type="button" className="btn secondary sm" onClick={onBack}>
            <ArrowLeft size={15} /> 返回
          </button>
          <h2 style={{ marginLeft: 6 }}>单据详情</h2>
        </div>
        <div className="pill-row">
          <StatusPill status={claim.status} />
          <RiskPill risk={claim.risk} />
          {claim.no_invoice && <span className="pill warn">需确认业务知情</span>}
          {claim.fast_path && <span className="pill info">快速通道</span>}
        </div>
      </div>

      {error && <div className="error-box">{error}</div>}
      {claim.status === "checking" && (
        <div className="card" style={{ borderLeft: "4px solid var(--brand)" }}>
          <div className="claim-item-top" style={{ marginBottom: 6 }}>
            <strong>Agent 实时调查推理流（{sseActive ? "SSE Live" : "轮询同步中"}）</strong>
            <span className="pill info">{liveEvents.length} 条事件</span>
          </div>
          <p className="muted" style={{ margin: "0 0 8px" }}>
            正在实时核查考勤 / 差旅 / 日历 / CRM / Hybrid RAG 制度与历史判例记忆，完成后将自动更新…
          </p>
          {liveEvents.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 6 }}>
              {liveEvents.map((ev, i) => (
                <div key={`${ev.event}-${i}`} className="tl-item">
                  <div className="tl-head">
                    <span>
                      <span className="pill info" style={{ marginRight: 6 }}>
                        {ev.event}
                      </span>
                      {typeof ev.data.tool === "string" && (
                        <strong>{ev.data.tool}</strong>
                      )}
                      {typeof ev.data.reason === "string" && (
                        <span>{ev.data.reason}</span>
                      )}
                    </span>
                    {typeof ev.data.latency_ms === "number" && (
                      <span className="muted">{ev.data.latency_ms} ms</span>
                    )}
                  </div>
                  {Boolean(ev.data.output || ev.data.comment || ev.data.model) && (
                    <div className="tl-body muted" style={{ wordBreak: "break-word" }}>
                      {typeof ev.data.output === "string"
                        ? ev.data.output
                        : typeof ev.data.comment === "string"
                          ? ev.data.comment
                          : `模型：${String(ev.data.model || "")}`}
                    </div>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>
      )}
      {isOwner && profile.roles.includes("finance") && (
        <div className="info-box">
          职责分离提示：当前账号具有财务审核权限，系统已禁止自审本人名下历史单据。
        </div>
      )}

      <div className="card">
        <div className="claim-item-top">
          <div>
            <h3 style={{ margin: "0 0 6px" }}>{claim.reason}</h3>
            <div className="pill-row">
              {(claim.reason_tags || []).map((tag) => (
                <span key={tag} className="pill muted">
                  {tag}
                </span>
              ))}
              {claim.client_name && <span className="pill info">客户：{claim.client_name}</span>}
            </div>
          </div>
          <div style={{ textAlign: "right" }}>
            <div className="kpi-value">¥ {claim.total}</div>
            <div className="muted">
              {claim.employee_id} · 版本 v{claim.version} · {claim.channel === "INTAKE" ? "个人账本" : "企业表单"}
            </div>
          </div>
        </div>

        {claim.reason_note && (
          <p className="muted" style={{ marginTop: 8 }}>
            补充背景：{claim.reason_note}
          </p>
        )}

        <div className="stepper">
          {claim.status === "rejected" ? (
            <span className="step-node rejected">已驳回</span>
          ) : (
            FLOW_STEPS.map((st, idx) => (
              <span
                key={st}
                className={`step-node ${
                  st === claim.status ? "active" : stepIndex > idx ? "done" : ""
                }`}
              >
                {STATUS_LABELS[st]}
              </span>
            ))
          )}
        </div>

        {claim.reject_reason && (
          <div className="error-box" style={{ marginTop: 10 }}>
            驳回原因：{claim.reject_reason}
          </div>
        )}
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0 }}>费用明细与零信任凭证</h3>
        <table>
          <thead>
            <tr>
              <th>日期 / 城市</th>
              <th>类别 / 商户</th>
              <th>票面品名</th>
              <th>金额</th>
              <th>凭证可信等级</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody>
            {claim.lines.map((line, idx) => {
              const pv = line.primary_voucher;
              return (
                <tr key={idx}>
                  <td>
                    {line.spent_date}
                    <div className="muted">{line.city}</div>
                  </td>
                  <td>
                    {line.category}
                    <div className="muted">{line.merchant || "-"}</div>
                  </td>
                  <td>
                    {pv?.item_name || (line.no_invoice ? "无票特批说明" : "-")}
                    {pv?.travel_route && <div className="muted">行程：{pv.travel_route}</div>}
                  </td>
                  <td>
                    <strong>¥ {line.amount}</strong>
                  </td>
                  <td>
                    <TrustPill trust={pv?.trust} />
                    <div className="muted">
                      {line.no_invoice
                        ? `无票：${line.explanation}`
                        : `发票号：${pv?.invoice_number || "无"}`}
                    </div>
                  </td>
                  <td>
                    {pv?.file_id ? (
                      <button
                        type="button"
                        className="btn secondary sm"
                        onClick={() => setPreviewFile({ id: pv.file_id!, filename: pv.filename })}
                      >
                        <Eye size={14} /> 查看附件
                      </button>
                    ) : (
                      <span className="muted">无文件</span>
                    )}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>

      <div className="card">
        <div className="claim-item-top" style={{ marginBottom: 8 }}>
          <h3 style={{ margin: 0 }}>风控证据链与 Agent 调查轨迹</h3>
          {(claim.tool_trace?.length || 0) > 0 && (
            <button
              type="button"
              className="btn secondary sm"
              onClick={() => setShowTrace((prev) => !prev)}
            >
              {showTrace ? "收起" : "展开"} Agent 工具调用轨迹（{claim.tool_trace?.length} 步）
            </button>
          )}
        </div>
        <EvidenceTimeline chain={claim.evidence_chain} />
        {showTrace && (claim.tool_trace?.length || 0) > 0 && (
          <div style={{ marginTop: 12, borderTop: "1px solid var(--border)", paddingTop: 10 }}>
            <h4 style={{ margin: "0 0 8px" }}>Agent 工具调用明细（只读 Trace）</h4>
            {claim.tool_trace!.map((step, idx) => (
              <div key={`${step.tool}-${idx}`} className="tl-item" style={{ marginBottom: 8 }}>
                <div className="tl-head">
                  <span>
                    <span
                      className={`pill ${step.tool === "critic_review" ? "warn" : "info"}`}
                      style={{ marginRight: 6 }}
                    >
                      {step.tool === "critic_review"
                        ? "双Agent质检 Critic"
                        : step.tool === "query_similar_cases"
                          ? "情景记忆检索"
                          : step.tool === "query_policy"
                            ? "Hybrid RAG制度"
                            : step.tool}
                    </span>
                    <span className="muted">参数：{JSON.stringify(step.input || {})}</span>
                  </span>
                  <span className="muted">{step.latency_ms} ms</span>
                </div>
                <div className="tl-body muted" style={{ whiteSpace: "pre-wrap", wordBreak: "break-word" }}>
                  返回：{step.output}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {versions.length > 0 && (
        <div className="card">
          <h3 style={{ marginTop: 0, display: "flex", alignItems: "center", gap: 6 }}>
            <History size={17} /> 不可变版本与审批留痕
          </h3>
          {versions.map((ver) => (
            <div key={ver.version} className="tl-item" style={{ marginBottom: 8 }}>
              <div className="tl-head">
                <span>
                  版本 v{ver.version} · ¥ {ver.total} · {STATUS_LABELS[ver.status_at_submit] || ver.status_at_submit}
                </span>
                <span className="muted">{ver.created_at}</span>
              </div>
              <div className="tl-body muted">
                审批路由快照：一级 {ver.approver_snapshot?.level1 || "-"} / 二级 {ver.approver_snapshot?.level2 || "-"}
                {(ver.approvals || []).map((ap) => (
                  <div key={ap.id} style={{ color: "var(--ink)", marginTop: 4 }}>
                    · {ap.stage === "level1" ? "一级审批" : "财务审核"}（{ap.actor_employee_id}）：
                    <strong>{ap.decision === "approve" ? "通过" : "驳回"}</strong>
                    {ap.reason ? ` — ${ap.reason}` : ""}
                  </div>
                ))}
              </div>
            </div>
          ))}
        </div>
      )}

      {canReply && (
        <div className="card">
          <h3 style={{ marginTop: 0 }}>提交补充说明（将触发 Agent 复核）</h3>
          <label className="field" style={{ marginTop: 0 }}>
            补充事实或行程解释（只读补充，不改金额和发票）
            <textarea value={replyText} onChange={(e) => setReplyText(e.target.value)} />
          </label>
          <div className="btn-row">
            <button type="button" className="btn" disabled={busy} onClick={() => void handleReply()}>
              <Send size={15} /> 提交补充说明
            </button>
          </div>
        </div>
      )}

      <div className="btn-row">
        {canEdit && (
          <button type="button" className="btn" onClick={() => onEditClaim(claim)}>
            修改并重提
          </button>
        )}
        {canWithdraw && (
          <button type="button" className="btn warn" disabled={busy} onClick={() => void handleWithdraw()}>
            <RotateCcw size={15} /> 撤回到草稿
          </button>
        )}
      </div>

      {previewFile && (
        <FilePreviewModal
          fileId={previewFile.id}
          filename={previewFile.filename}
          onClose={() => setPreviewFile(null)}
        />
      )}
    </div>
  );
}
