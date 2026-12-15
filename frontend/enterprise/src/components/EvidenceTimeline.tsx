import { useState } from "react";
import {
  AlertTriangle,
  Bot,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Database,
  MessageSquare,
  ShieldCheck,
} from "lucide-react";

interface TimelineEntry {
  kind: "rule" | "tool" | "semantic" | "model" | "warn" | "reply" | "disambig";
  title: string;
  body: string;
}

function classifyLine(line: string): TimelineEntry {
  if (line.startsWith("工具 ")) {
    const idx = line.indexOf("：");
    return {
      kind: "tool",
      title: idx > 0 ? line.slice(0, idx) : "工具调用",
      body: idx > 0 ? line.slice(idx + 1) : line,
    };
  }
  if (line.startsWith("语义核查：")) {
    return { kind: "semantic", title: "语义异常识别", body: line.slice("语义核查：".length) };
  }
  if (line.startsWith("调查模型")) {
    const idx = line.indexOf("：");
    return {
      kind: "model",
      title: idx > 0 ? line.slice(0, idx) : "调查模型结论",
      body: idx > 0 ? line.slice(idx + 1) : line,
    };
  }
  if (line.includes("消歧") && line.includes("合理")) {
    return { kind: "disambig", title: "跨城时间线消歧通过", body: line };
  }
  if (line.startsWith("未验证维度：") || line.startsWith("第 1 层不通过")) {
    return { kind: "warn", title: line.startsWith("未验证维度：") ? "数据源降级提醒" : "硬规则拦截", body: line };
  }
  if (line.startsWith("待员工补充：") || line.startsWith("员工补充：")) {
    return {
      kind: "reply",
      title: line.startsWith("待员工补充：") ? "Agent 追问员工" : "员工补充回复",
      body: line.includes("：") ? line.split("：").slice(1).join("：") : line,
    };
  }
  return { kind: "rule", title: "规则与证据记录", body: line };
}

export function EvidenceTimeline({ chain }: { chain: string[] }) {
  const [expandedTools, setExpandedTools] = useState<Record<number, boolean>>({});

  if (!chain || chain.length === 0) {
    return <p className="muted">还没有生成证据链。</p>;
  }

  return (
    <div className="timeline">
      {chain.map((raw, idx) => {
        const entry = classifyLine(raw);
        const isTool = entry.kind === "tool";
        const isOpen = !isTool || Boolean(expandedTools[idx]);
        const icon =
          entry.kind === "tool" ? (
            <Database size={15} />
          ) : entry.kind === "semantic" || entry.kind === "warn" ? (
            <AlertTriangle size={15} />
          ) : entry.kind === "model" ? (
            <Bot size={15} />
          ) : entry.kind === "disambig" ? (
            <CheckCircle2 size={15} />
          ) : entry.kind === "reply" ? (
            <MessageSquare size={15} />
          ) : (
            <ShieldCheck size={15} />
          );

        return (
          <div key={idx} className={`tl-item ${entry.kind === "disambig" ? "model" : entry.kind}`}>
            <div className="tl-head">
              <span className="pill-row">
                {icon}
                <span>{entry.title}</span>
              </span>
              {isTool && (
                <button
                  type="button"
                  className="btn secondary sm"
                  onClick={() => setExpandedTools((prev) => ({ ...prev, [idx]: !prev[idx] }))}
                >
                  {isOpen ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
                  {isOpen ? "收起返回" : "查看工具返回"}
                </button>
              )}
            </div>
            {isOpen && <div className="tl-body">{entry.body}</div>}
          </div>
        );
      })}
    </div>
  );
}
