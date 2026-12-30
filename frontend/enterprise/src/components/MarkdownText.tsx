import type { ReactNode } from "react";

const RISK_ZH: Record<string, string> = {
  low: "低风险",
  medium: "中风险",
  high: "高风险",
};

const UUID_RE = /\b([0-9a-fA-F]{8})-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b/g;
const TABLE_SEP_RE = /^\s*\|?[\s:-]+\|[\s|:-]*$/;
const HEADING_RE = /^(#{1,4})\s+(.+)$/;
const UL_RE = /^\s*[-*•]\s+(.+)$/;
const OL_RE = /^\s*\d+[.、]\s+(.+)$/;

// Inline tokens: **bold**, `code`, and single *italic* (avoiding invoice names like *住宿服务*房费)
const INLINE_RE = /(\*\*[^*\n]+?\*\*|`[^`\n]+?`|(?<!\*)\*[^\s*\n](?:[^*\n]*?[^\s*\n])?\*(?!\*))/g;

export function humanizeAgentText(raw: string): string {
  return raw
    .replace(/\bfin_review\s*(?:[（(][^）)\n]{1,12}[）)])?/g, "待财务审核")
    .replace(/\bmgr_review\s*(?:[（(][^）)\n]{1,12}[）)])?/g, "待经理审批")
    .replace(/\bneed_info\s*(?:[（(][^）)\n]{1,12}[）)])?/g, "待补充")
    .replace(/\brisk\s*=\s*(low|medium|high)\b/gi, (_, lvl: string) => RISK_ZH[lvl.toLowerCase()] || lvl)
    .replace(UUID_RE, (_, shortId: string) => `#${shortId}`);
}

function splitTableRow(line: string): string[] {
  let trimmed = line.trim();
  if (trimmed.startsWith("|")) trimmed = trimmed.slice(1);
  if (trimmed.endsWith("|")) trimmed = trimmed.slice(0, -1);
  return trimmed.split("|").map((cell) => cell.trim());
}

function renderInline(text: string, keyPrefix: string): ReactNode[] {
  const nodes: ReactNode[] = [];
  let lastIndex = 0;
  let matchIndex = 0;
  INLINE_RE.lastIndex = 0;

  let match: RegExpExecArray | null;
  while ((match = INLINE_RE.exec(text)) !== null) {
    if (match.index > lastIndex) {
      nodes.push(text.slice(lastIndex, match.index));
    }
    const token = match[0];
    const key = `${keyPrefix}-${matchIndex++}`;
    if (token.startsWith("**") && token.endsWith("**") && token.length > 4) {
      nodes.push(<strong key={key}>{token.slice(2, -2)}</strong>);
    } else if (token.startsWith("`") && token.endsWith("`") && token.length > 2) {
      nodes.push(<code key={key}>{token.slice(1, -1)}</code>);
    } else if (token.startsWith("*") && token.endsWith("*") && token.length > 2) {
      nodes.push(<em key={key}>{token.slice(1, -1)}</em>);
    } else {
      nodes.push(token);
    }
    lastIndex = match.index + token.length;
  }

  if (lastIndex < text.length) {
    nodes.push(text.slice(lastIndex));
  }
  return nodes;
}

export function MarkdownText({
  text,
  humanize = true,
}: {
  text: string;
  humanize?: boolean;
}) {
  const source = (humanize ? humanizeAgentText(text || "") : text || "").replace(/\r\n/g, "\n");
  const lines = source.split("\n");
  const blocks: ReactNode[] = [];
  let i = 0;
  let blockKey = 0;

  while (i < lines.length) {
    const line = lines[i];
    if (!line.trim()) {
      i++;
      continue;
    }

    // GFM pipe table: header row + separator row + 1+ body rows
    if (
      line.includes("|") &&
      i + 1 < lines.length &&
      TABLE_SEP_RE.test(lines[i + 1]) &&
      lines[i + 1].includes("-")
    ) {
      const headers = splitTableRow(line);
      i += 2;
      const rows: string[][] = [];
      while (i < lines.length && lines[i].trim() && lines[i].includes("|")) {
        rows.push(splitTableRow(lines[i]));
        i++;
      }
      const key = `t-${blockKey++}`;
      blocks.push(
        <div key={key} className="md-table-wrap">
          <table>
            <thead>
              <tr>
                {headers.map((cell, ci) => (
                  <th key={`${key}-h-${ci}`}>{renderInline(cell, `${key}-h-${ci}`)}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((row, ri) => (
                <tr key={`${key}-r-${ri}`}>
                  {headers.map((_, ci) => (
                    <td key={`${key}-c-${ri}-${ci}`}>
                      {renderInline(row[ci] ?? "", `${key}-c-${ri}-${ci}`)}
                    </td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      );
      continue;
    }

    // Heading (# .. ####)
    const headingMatch = HEADING_RE.exec(line.trim());
    if (headingMatch) {
      const key = `h-${blockKey++}`;
      blocks.push(<h4 key={key}>{renderInline(headingMatch[2], key)}</h4>);
      i++;
      continue;
    }

    // Unordered list
    if (UL_RE.test(line)) {
      const items: string[] = [];
      while (i < lines.length) {
        const m = UL_RE.exec(lines[i]);
        if (!m) break;
        items.push(m[1]);
        i++;
      }
      const key = `ul-${blockKey++}`;
      blocks.push(
        <ul key={key}>
          {items.map((item, idx) => (
            <li key={`${key}-${idx}`}>{renderInline(item, `${key}-${idx}`)}</li>
          ))}
        </ul>
      );
      continue;
    }

    // Ordered list
    if (OL_RE.test(line)) {
      const items: string[] = [];
      while (i < lines.length) {
        const m = OL_RE.exec(lines[i]);
        if (!m) break;
        items.push(m[1]);
        i++;
      }
      const key = `ol-${blockKey++}`;
      blocks.push(
        <ol key={key}>
          {items.map((item, idx) => (
            <li key={`${key}-${idx}`}>{renderInline(item, `${key}-${idx}`)}</li>
          ))}
        </ol>
      );
      continue;
    }

    // Paragraph: collect consecutive plain lines
    const paraLines: string[] = [];
    while (i < lines.length) {
      const cur = lines[i];
      if (!cur.trim()) break;
      if (
        HEADING_RE.test(cur.trim()) ||
        UL_RE.test(cur) ||
        OL_RE.test(cur) ||
        (cur.includes("|") &&
          i + 1 < lines.length &&
          TABLE_SEP_RE.test(lines[i + 1]) &&
          lines[i + 1].includes("-"))
      ) {
        break;
      }
      paraLines.push(cur);
      i++;
    }
    const key = `p-${blockKey++}`;
    blocks.push(
      <p key={key}>
        {paraLines.map((pl, idx) => (
          <span key={`${key}-l-${idx}`}>
            {idx > 0 && <br />}
            {renderInline(pl, `${key}-l-${idx}`)}
          </span>
        ))}
      </p>
    );
  }

  return <div className="md-content">{blocks}</div>;
}
