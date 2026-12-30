import { useState } from "react";
import { HelpCircle, Send } from "lucide-react";
import { apiFetch } from "../api/client";
import { MarkdownText } from "../components/MarkdownText";
import type { PolicyCitation } from "../types";

const PRESETS = [
  "员工餐饮标准是多少",
  "无票报销单次和年度限额是多少",
  "员工可以报销客户招待吗",
  "多张发票拆单规则是什么",
];

export function PolicyAskPage() {
  const [question, setQuestion] = useState("员工餐饮标准是多少");
  const [answer, setAnswer] = useState("");
  const [citations, setCitations] = useState<PolicyCitation[]>([]);
  const [retrievalMode, setRetrievalMode] = useState("");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  async function ask(text: string) {
    setLoading(true);
    setError("");
    try {
      const res = await apiFetch<{
        answer: string;
        citations?: PolicyCitation[];
        retrieval_mode?: string;
      }>("/api/policy/ask", {
        method: "POST",
        body: JSON.stringify({ text }),
      });
      setAnswer(res.answer);
      setCitations(res.citations || []);
      setRetrievalMode(res.retrieval_mode || "");
    } catch (err) {
      setError(err instanceof Error ? err.message : "查询制度失败");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div>
      <div className="page-header">
        <h2>公司报销制度问答（Hybrid RAG · 实时读取生效参数）</h2>
      </div>
      {error && <div className="error-box">{error}</div>}
      <div className="card">
        <div className="demo-grid">
          {PRESETS.map((q) => (
            <button
              key={q}
              type="button"
              className={`chip ${question === q ? "active" : ""}`}
              onClick={() => {
                setQuestion(q);
                void ask(q);
              }}
            >
              <HelpCircle size={13} /> {q}
            </button>
          ))}
        </div>
        <label className="field">
          输入想查询的制度问题
          <input value={question} onChange={(e) => setQuestion(e.target.value)} />
        </label>
        <div className="btn-row">
          <button type="button" className="btn" disabled={loading} onClick={() => void ask(question)}>
            <Send size={15} /> {loading ? "查询中…" : "查询制度"}
          </button>
        </div>
        {answer && (
          <div className="info-box rich">
            <MarkdownText text={answer} humanize={false} />
          </div>
        )}
        {citations.length > 0 && (
          <div style={{ marginTop: 12, borderTop: "1px solid var(--border)", paddingTop: 10 }}>
            <div className="claim-item-top" style={{ marginBottom: 8 }}>
              <strong>检索命中来源（{retrievalMode || "hybrid"}）</strong>
              <span className="muted">BM25 + 语义向量 + RRF 融合排序</span>
            </div>
            {citations.map((cit) => (
              <div key={cit.id} className="tl-item" style={{ marginBottom: 8 }}>
                <div className="tl-head">
                  <span className="pill info">{cit.section}</span>
                  <span className="muted">
                    RRF {cit.rrf_score.toFixed(4)} · BM25 {cit.bm25_score.toFixed(2)} · 向量 {cit.dense_score.toFixed(2)}
                  </span>
                </div>
                <div className="tl-body muted">
                  <MarkdownText text={cit.excerpt} humanize={false} />
                </div>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
