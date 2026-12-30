import { useCallback, useEffect, useState } from "react";
import { Download, FileSpreadsheet, RefreshCw, Search, Sparkles, Users } from "lucide-react";
import {
  Area,
  AreaChart,
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Legend,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { apiFetch } from "../api/client";
import { MarkdownText } from "../components/MarkdownText";
import type { ExportResult, SpendSummary } from "../types";

const PIE_COLORS = ["#0f6b47", "#2b6cb0", "#d97706", "#805ad5", "#0891b2", "#64748b"];
const RISK_COLORS: Record<string, string> = {
  低: "#0f6b47",
  中: "#d97706",
  高: "#b91c1c",
  未分级: "#64748b",
};

function toChartRows(rows: Array<{ name: string; amount: string }>) {
  return rows.map((item) => ({
    name: item.name,
    amount: Number(item.amount) || 0,
  }));
}

interface AnalyticsAnswer {
  answer: string;
  highlights: string[];
  cited_claim_ids: string[];
  tool_trace: Array<{ tool: string; input: Record<string, unknown>; output: string; latency_ms: number }>;
  scope_department: string;
  model: string;
  compacted?: boolean;
  conversation_summary?: string;
  history_turns_used?: number;
  estimated_tokens?: number;
}

interface ChatTurn {
  role: "user" | "assistant";
  content: string;
  answer?: AnalyticsAnswer;
}

interface CopilotCardProps {
  turns: ChatTurn[];
  question: string;
  busy: boolean;
  error: string;
  showTrace: boolean;
  onQuestionChange: (val: string) => void;
  onAsk: (preset?: string) => void;
  onReset: () => void;
  onToggleTrace: () => void;
  onOpenDetail?: (claimId: string) => void;
}

function FinanceCopilotCard({
  turns,
  question,
  busy,
  error,
  showTrace,
  onQuestionChange,
  onAsk,
  onReset,
  onToggleTrace,
  onOpenDetail,
}: CopilotCardProps) {
  const latestWithSummary = [...turns].reverse().find((t) => t.answer?.compacted);
  return (
    <div className="card">
      <div className="claim-item-top" style={{ marginBottom: 8 }}>
        <h3 style={{ margin: 0, display: "flex", alignItems: "center", gap: 6 }}>
          <Sparkles size={17} /> AI 财务经营分析助手
        </h3>
        <div className="pill-row">
          <span className="muted">多轮追问 · 受控只读工具 · 自动上下文压缩</span>
          {turns.length > 0 && (
            <button type="button" className="btn secondary sm" disabled={busy} onClick={onReset}>
              清空对话
            </button>
          )}
        </div>
      </div>
      <div className="demo-grid" style={{ marginBottom: 8 }}>
        {[
          "当前哪类费用占比最高？有哪些高风险单据？",
          "各团队支出分布与高风险金额情况如何？",
          "对比当前费用标准，哪些类别接近上限？",
        ].map((preset) => (
          <button
            key={preset}
            type="button"
            className="chip"
            disabled={busy}
            onClick={() => onAsk(preset)}
          >
            {preset}
          </button>
        ))}
      </div>
      {latestWithSummary?.answer?.compacted && (
        <div className="pill-row" style={{ marginBottom: 8 }}>
          <span className="pill warn">
            上下文已自动压缩 · {latestWithSummary.answer.conversation_summary}
          </span>
        </div>
      )}
      {turns.length > 0 && (
        <div
          style={{
            display: "grid",
            gap: 10,
            marginBottom: 10,
            maxHeight: 420,
            overflowY: "auto",
            paddingRight: 4,
          }}
        >
          {turns.map((turn, idx) => (
            <div
              key={idx}
              style={{
                padding: "10px 12px",
                borderRadius: 10,
                background: turn.role === "user" ? "#f4f7f5" : "#fff",
                border: "1px solid var(--border)",
              }}
            >
              <div className="muted" style={{ fontSize: "0.78rem", marginBottom: 4 }}>
                {turn.role === "user" ? "提问" : `AI 分析（${turn.answer?.model || "assistant"}）`}
              </div>
              {turn.role === "assistant" ? (
                <MarkdownText text={turn.content} />
              ) : (
                <p style={{ margin: 0, lineHeight: 1.6 }}>{turn.content}</p>
              )}
              {turn.answer && (
                <div style={{ marginTop: 8 }}>
                  {turn.answer.highlights.length > 0 && (
                    <div className="pill-row" style={{ marginBottom: 6 }}>
                      {turn.answer.highlights.map((item, hi) => (
                        <span key={hi} className="pill info">
                          {item}
                        </span>
                      ))}
                    </div>
                  )}
                  <div className="claim-item-top">
                    <div className="pill-row">
                      {turn.answer.cited_claim_ids.map((cid) => (
                        <button
                          key={cid}
                          type="button"
                          className="btn secondary sm"
                          onClick={() => onOpenDetail?.(cid)}
                        >
                          查看单据 {cid.slice(0, 8)}…
                        </button>
                      ))}
                    </div>
                    {idx === turns.length - 1 && turn.answer.tool_trace.length > 0 && (
                      <button type="button" className="btn secondary sm" onClick={onToggleTrace}>
                        {showTrace ? "收起" : "查看"}工具调用（{turn.answer.tool_trace.length}）
                      </button>
                    )}
                  </div>
                  {idx === turns.length - 1 && showTrace && turn.answer.tool_trace.length > 0 && (
                    <div style={{ marginTop: 8 }}>
                      {turn.answer.tool_trace.map((step, sIdx) => (
                        <div key={sIdx} className="muted" style={{ fontSize: "0.84rem", marginTop: 4 }}>
                          · <strong>{step.tool}</strong>({JSON.stringify(step.input)}) → {step.output}（{step.latency_ms} ms）
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
      )}
      <div className="btn-row" style={{ alignItems: "stretch" }}>
        <input
          style={{ flex: 1 }}
          placeholder="输入想追问的财务统计或风险问题（支持继续追问，如：其中研发部最高那笔是谁提的？）"
          value={question}
          onChange={(e) => onQuestionChange(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter") {
              e.preventDefault();
              onAsk();
            }
          }}
        />
        <button type="button" className="btn" disabled={busy || !question.trim()} onClick={() => onAsk()}>
          <Sparkles size={14} /> {busy ? "分析中…" : "分析"}
        </button>
      </div>
      {error && (
        <div className="error-box" style={{ marginTop: 10 }}>
          {error}
        </div>
      )}
    </div>
  );
}

interface Props {
  mode: "summary" | "export";
  endpoint?: string;
  title?: string;
  allowDepartmentFilter?: boolean;
  onDrillEmployee?: (departmentId: string, employeeId: string, month: string) => void;
  onOpenDetail?: (claimId: string) => void;
}

export function FinanceAnalyticsPage({
  mode,
  endpoint = "/api/finance/summary",
  title = "费用分布与月度开销观测",
  allowDepartmentFilter = true,
  onDrillEmployee,
  onOpenDetail,
}: Props) {
  const [summary, setSummary] = useState<SpendSummary | null>(null);
  const [selectedMonth, setSelectedMonth] = useState("");
  const [selectedDept, setSelectedDept] = useState("");
  const [activeTeamId, setActiveTeamId] = useState("");
  const [exported, setExported] = useState<ExportResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [aiQuestion, setAiQuestion] = useState("");
  const [aiBusy, setAiBusy] = useState(false);
  const [aiError, setAiError] = useState("");
  const [chatTurns, setChatTurns] = useState<ChatTurn[]>([]);
  const [showAiTrace, setShowAiTrace] = useState(false);

  const loadSummary = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const params = new URLSearchParams();
      if (selectedMonth) params.set("month", selectedMonth);
      if (allowDepartmentFilter && selectedDept) params.set("department_id", selectedDept);
      const qs = params.toString();
      const data = await apiFetch<SpendSummary>(qs ? `${endpoint}?${qs}` : endpoint);
      setSummary(data);
      const teams = data.teams || [];
      if (teams.length > 0) {
        setActiveTeamId((prev) => (teams.some((t) => t.department_id === prev) ? prev : teams[0].department_id));
      } else {
        setActiveTeamId("");
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "加载费用分布失败");
    } finally {
      setLoading(false);
    }
  }, [endpoint, selectedMonth, selectedDept, allowDepartmentFilter]);

  useEffect(() => {
    if (mode === "summary") {
      void loadSummary();
    }
  }, [mode, loadSummary]);

  async function handleAskAi(presetText?: string) {
    const q = (presetText ?? aiQuestion).trim();
    if (!q) return;
    if (presetText) setAiQuestion(presetText);
    const historyPayload = chatTurns.map((t) => ({ role: t.role, content: t.content }));
    setAiBusy(true);
    setAiError("");
    try {
      const res = await apiFetch<AnalyticsAnswer>("/api/finance/ask", {
        method: "POST",
        body: JSON.stringify({
          question: q,
          department_id: allowDepartmentFilter ? selectedDept : "",
          month: selectedMonth,
          history: historyPayload,
        }),
      });
      setChatTurns((prev) => [
        ...prev,
        { role: "user", content: q },
        { role: "assistant", content: res.answer, answer: res },
      ]);
      if (!presetText) setAiQuestion("");
    } catch (err) {
      setAiError(err instanceof Error ? err.message : "AI 经营分析失败");
    } finally {
      setAiBusy(false);
    }
  }

  function handleResetAi() {
    setChatTurns([]);
    setAiError("");
    setShowAiTrace(false);
  }

  async function handleExport() {
    if (!window.confirm("确认导出当前全部已通过的报销单并归档？系统不直接执行打款。")) return;
    setLoading(true);
    setError("");
    try {
      const res = await apiFetch<ExportResult>("/api/finance/exports", {
        method: "POST",
        body: JSON.stringify({ confirm: true }),
      });
      setExported(res);
    } catch (err) {
      setError(err instanceof Error ? err.message : "导出失败");
    } finally {
      setLoading(false);
    }
  }

  function downloadCsv() {
    if (!exported || exported.items.length === 0) return;
    const header = ["单号", "版本", "员工", "部门", "金额", "币种", "事由", "通过时间"];
    const rows = exported.items.map((i) => [
      i.id,
      String(i.version),
      i.employee_id,
      i.department,
      i.amount,
      i.currency,
      i.reason.replace(/"/g, '""'),
      i.approved_at,
    ]);
    const csv = [header, ...rows].map((r) => r.map((v) => `"${v}"`).join(",")).join("\n");
    const blob = new Blob(["\ufeff" + csv], { type: "text/csv;charset=utf-8;" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "expenseguard-payment-export.csv";
    a.click();
    URL.revokeObjectURL(url);
  }

  if (mode === "export") {
    return (
      <div>
        <div className="page-header">
          <h2>付款清单导出与归档</h2>
        </div>
      <FinanceCopilotCard
        turns={chatTurns}
        question={aiQuestion}
        busy={aiBusy}
        error={aiError}
        showTrace={showAiTrace}
        onQuestionChange={setAiQuestion}
        onAsk={(preset) => void handleAskAi(preset)}
        onReset={handleResetAi}
        onToggleTrace={() => setShowAiTrace((prev) => !prev)}
        onOpenDetail={onOpenDetail}
      />

      {error && <div className="error-box">{error}</div>}
        <div className="card">
          <p className="muted" style={{ marginTop: 0 }}>
            导出当前状态为“已通过”的报销单，并将单据推进至“已归档”。这里不包含直接转账按钮。
          </p>
          <div className="btn-row">
            <button type="button" className="btn" disabled={loading} onClick={() => void handleExport()}>
              <FileSpreadsheet size={15} /> {loading ? "导出中…" : "确认导出并归档"}
            </button>
            {exported && exported.count > 0 && (
              <button type="button" className="btn secondary" onClick={downloadCsv}>
                <Download size={15} /> 下载 CSV 表格
              </button>
            )}
          </div>
        </div>

        {exported && (
          <div className="card">
            <h3 style={{ marginTop: 0 }}>本次导出结果（共 {exported.count} 笔）</h3>
            {exported.count === 0 ? (
              <p className="muted">当前没有待导出的已通过单据。</p>
            ) : (
              <table>
                <thead>
                  <tr>
                    <th>单号</th>
                    <th>员工</th>
                    <th>部门</th>
                    <th>金额</th>
                    <th>事由</th>
                  </tr>
                </thead>
                <tbody>
                  {exported.items.map((item) => (
                    <tr key={item.id}>
                      <td>{item.id.slice(0, 8)}…</td>
                      <td>{item.employee_id}</td>
                      <td>{item.department}</td>
                      <td>
                        {item.amount} {item.currency}
                      </td>
                      <td>{item.reason}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        )}
      </div>
    );
  }

  const deptRows = toChartRows(summary?.department || []);
  const catRows = toChartRows(summary?.category || []);
  const riskRows = toChartRows(summary?.risk || []);
  const monthlyRows = (summary?.monthly || []).map((m) => ({
    month: m.month,
    amount: Number(m.amount) || 0,
    highRiskAmount: Number(m.high_risk_amount) || 0,
    count: m.count,
  }));
  const teams = summary?.teams || [];
  const activeTeam = teams.find((t) => t.department_id === activeTeamId) || teams[0] || null;
  const totalSpend = deptRows.reduce((s, r) => s + r.amount, 0);

  return (
    <div>
      <div className="page-header">
        <div>
          <h2 style={{ marginBottom: 4 }}>{title}</h2>
          <span className="muted">已自动排除草稿与已驳回单据 · 支持按月与按团队成员下钻</span>
        </div>
        <button type="button" className="btn secondary" disabled={loading} onClick={() => void loadSummary()}>
          <RefreshCw size={15} /> 刷新统计
        </button>
      </div>

      <div className="card">
        <div className="grid-2">
          <label className="field" style={{ marginTop: 0 }}>
            观测月份筛选
            <select value={selectedMonth} onChange={(e) => setSelectedMonth(e.target.value)}>
              <option value="">全部月份（累计视图）</option>
              {(summary?.available_months || []).map((m) => (
                <option key={m} value={m}>
                  {m}
                </option>
              ))}
            </select>
          </label>
          {allowDepartmentFilter && (
            <label className="field" style={{ marginTop: 0 }}>
              部门 / 团队筛选
              <select value={selectedDept} onChange={(e) => setSelectedDept(e.target.value)}>
                <option value="">全部团队</option>
                {(summary?.departments || []).map((d) => (
                  <option key={d.id} value={d.id}>
                    {d.name}（{d.id}）
                  </option>
                ))}
              </select>
            </label>
          )}
        </div>
      </div>

      {error && <div className="error-box">{error}</div>}

      <div className="kpi-grid">
        <div className="kpi-card">
          <div className="kpi-label">{selectedMonth ? `${selectedMonth} 有效总额` : "有效申报总额"}</div>
          <div className="kpi-value">¥ {totalSpend.toFixed(2)}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">涉及团队数</div>
          <div className="kpi-value">{teams.length || deptRows.length}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">有记录月份数</div>
          <div className="kpi-value">{monthlyRows.length}</div>
        </div>
        <div className="kpi-card">
          <div className="kpi-label">高风险金额占比</div>
          <div className="kpi-value">
            {totalSpend > 0
              ? (((riskRows.find((r) => r.name === "高")?.amount || 0) / totalSpend) * 100).toFixed(1)
              : "0.0"}
            %
          </div>
        </div>
      </div>

      <FinanceCopilotCard
        turns={chatTurns}
        question={aiQuestion}
        busy={aiBusy}
        error={aiError}
        showTrace={showAiTrace}
        onQuestionChange={setAiQuestion}
        onAsk={(preset) => void handleAskAi(preset)}
        onReset={handleResetAi}
        onToggleTrace={() => setShowAiTrace((prev) => !prev)}
        onOpenDetail={onOpenDetail}
      />

      <div className="card">
        <h3 style={{ marginTop: 0 }}>每月开销趋势观测（元）</h3>
        {monthlyRows.length === 0 ? (
          <p className="muted">暂无按月统计数据</p>
        ) : (
          <div style={{ width: "100%", height: 260 }}>
            <ResponsiveContainer>
              <AreaChart data={monthlyRows} margin={{ top: 10, right: 20, left: 10 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e4ebe7" />
                <XAxis dataKey="month" />
                <YAxis />
                <Tooltip formatter={(val, name) => [`¥ ${val}`, name === "amount" ? "月总开销" : "高风险金额"]} />
                <Legend formatter={(val) => (val === "amount" ? "月总开销" : "高风险金额")} />
                <Area
                  type="monotone"
                  dataKey="amount"
                  stroke="#0f6b47"
                  fill="#cbeadf"
                  strokeWidth={2}
                />
                <Area
                  type="monotone"
                  dataKey="highRiskAmount"
                  stroke="#b91c1c"
                  fill="#fbd5d5"
                  strokeWidth={2}
                />
              </AreaChart>
            </ResponsiveContainer>
          </div>
        )}
      </div>

      {teams.length > 0 && (
        <div className="card">
          <h3 style={{ marginTop: 0, display: "flex", alignItems: "center", gap: 6 }}>
            <Users size={17} /> 按团队与员工开销下钻
          </h3>
          <div className="demo-grid" style={{ marginBottom: 14 }}>
            {teams.map((t) => (
              <button
                key={t.department_id}
                type="button"
                className={`chip ${activeTeam?.department_id === t.department_id ? "active" : ""}`}
                onClick={() => setActiveTeamId(t.department_id)}
              >
                {t.department_name} · ¥ {t.total}（{t.claim_count} 单）
              </button>
            ))}
          </div>

          {activeTeam && (
            <div>
              <div className="muted" style={{ marginBottom: 10 }}>
                当前团队：<strong>{activeTeam.department_name}</strong> · 有效报销 {activeTeam.claim_count} 笔 · 总额 ¥{" "}
                {activeTeam.total} · 高风险 {activeTeam.high_risk_count} 笔 · 无票 {activeTeam.no_invoice_count} 笔
              </div>
              <table>
                <thead>
                  <tr>
                    <th>员工</th>
                    <th>职级</th>
                    <th>有效笔数</th>
                    <th>审批中</th>
                    <th>已通过</th>
                    <th>高风险 / 无票</th>
                    <th>累计金额</th>
                    {onDrillEmployee && <th>明细</th>}
                  </tr>
                </thead>
                <tbody>
                  {activeTeam.members.map((m) => (
                    <tr key={m.employee_id}>
                      <td>
                        <strong>{m.employee_id}</strong> {m.employee_name}
                      </td>
                      <td>{m.rank || "-"}</td>
                      <td>{m.claim_count}</td>
                      <td>{m.pending_count}</td>
                      <td>{m.approved_count}</td>
                      <td>
                        {m.high_risk_count} / {m.no_invoice_count}
                      </td>
                      <td>
                        <strong>¥ {m.total}</strong>
                      </td>
                      {onDrillEmployee && (
                        <td>
                          <button
                            type="button"
                            className="btn secondary sm"
                            onClick={() =>
                              onDrillEmployee(activeTeam.department_id, m.employee_id, selectedMonth)
                            }
                          >
                            <Search size={13} /> 查单据
                          </button>
                        </td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      <div className="grid-2">
        <div className="card">
          <h3 style={{ marginTop: 0 }}>按部门支出对比（元）</h3>
          {deptRows.length === 0 ? (
            <p className="muted">暂无数据</p>
          ) : (
            <div style={{ width: "100%", height: 260 }}>
              <ResponsiveContainer>
                <BarChart data={deptRows} layout="vertical" margin={{ left: 16, right: 20 }}>
                  <CartesianGrid strokeDasharray="3 3" stroke="#e4ebe7" />
                  <XAxis type="number" />
                  <YAxis type="category" dataKey="name" width={74} />
                  <Tooltip formatter={(val) => [`¥ ${val}`, "金额"]} />
                  <Bar dataKey="amount" fill="#0f6b47" radius={[0, 6, 6, 0]} />
                </BarChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>

        <div className="card">
          <h3 style={{ marginTop: 0 }}>按费用类别占比（元）</h3>
          {catRows.length === 0 ? (
            <p className="muted">暂无数据</p>
          ) : (
            <div style={{ width: "100%", height: 260 }}>
              <ResponsiveContainer>
                <PieChart>
                  <Pie
                    data={catRows}
                    dataKey="amount"
                    nameKey="name"
                    cx="50%"
                    cy="50%"
                    innerRadius={52}
                    outerRadius={88}
                    paddingAngle={2}
                  >
                    {catRows.map((_, idx) => (
                      <Cell key={idx} fill={PIE_COLORS[idx % PIE_COLORS.length]} />
                    ))}
                  </Pie>
                  <Tooltip formatter={(val) => [`¥ ${val}`, "金额"]} />
                  <Legend />
                </PieChart>
              </ResponsiveContainer>
            </div>
          )}
        </div>
      </div>

      <div className="card">
        <h3 style={{ marginTop: 0 }}>按风控风险等级分布（元）</h3>
        {riskRows.length === 0 ? (
          <p className="muted">暂无数据</p>
        ) : (
          <div style={{ width: "100%", height: 220 }}>
            <ResponsiveContainer>
              <BarChart data={riskRows} margin={{ top: 10, right: 20, left: 10 }}>
                <CartesianGrid strokeDasharray="3 3" stroke="#e4ebe7" />
                <XAxis dataKey="name" />
                <YAxis />
                <Tooltip formatter={(val) => [`¥ ${val}`, "金额"]} />
                <Bar dataKey="amount" radius={[6, 6, 0, 0]}>
                  {riskRows.map((entry, idx) => (
                    <Cell key={idx} fill={RISK_COLORS[entry.name] || "#0f6b47"} />
                  ))}
                </Bar>
              </BarChart>
            </ResponsiveContainer>
          </div>
        )}
      </div>
    </div>
  );
}
