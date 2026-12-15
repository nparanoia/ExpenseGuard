export type ClaimStatus =
  | "draft"
  | "checking"
  | "need_info"
  | "mgr_review"
  | "fin_review"
  | "approved"
  | "rejected"
  | "archived";

export type RiskLevel = "low" | "medium" | "high" | null;
export type TrustLevel = "L1" | "L2" | "L3";

export interface UserProfile {
  email: string;
  name: string;
  employee_id: string | null;
  roles: string[];
  department: string | null;
  acknowledged?: boolean;
}

export interface PrimaryVoucher {
  id?: string;
  kind?: string;
  trust?: TrustLevel;
  invoice_code?: string | null;
  invoice_number?: string | null;
  file_id?: string;
  sha256?: string;
  stated_amount?: string;
  xml_amount?: string;
  xml_amount_mismatch?: boolean;
  xml_number_mismatch?: boolean;
  item_name?: string;
  xml_item_names?: string[];
  seller?: string;
  filename?: string;
  travel_route?: string;
}

export interface ClaimLine {
  amount: string;
  spent_date: string;
  category: string;
  quantity: number;
  merchant: string;
  description: string;
  city: string;
  no_invoice: boolean;
  explanation: string;
  primary_voucher?: PrimaryVoucher | null;
}

export interface ToolTraceEvent {
  tool: string;
  input: Record<string, unknown>;
  output: string;
  start_time: string;
  end_time: string;
  latency_ms: number;
}

export interface AgentStreamEvent {
  seq?: number;
  event: string;
  data: Record<string, unknown>;
}

export interface PolicyCitation {
  id: string;
  section: string;
  excerpt: string;
  bm25_score: number;
  dense_score: number;
  rrf_score: number;
}

export interface Claim {
  id: string;
  employee_id: string;
  channel: "FORM" | "INTAKE";
  status: ClaimStatus;
  version: number;
  investigation_rounds: number;
  reason: string;
  reason_tags: string[];
  client_name: string;
  reason_note: string;
  total: string;
  risk: RiskLevel;
  fast_path: boolean;
  no_invoice: boolean;
  external_ref: string | null;
  evidence_chain: string[];
  tool_trace?: ToolTraceEvent[];
  lines: ClaimLine[];
  reject_reason: string;
  trace_id?: string | null;
  summary: string;
  created_at: string;
  employee_name?: string;
  department_id?: string;
  department_name?: string;
}

export interface ApprovalRecord {
  id: string;
  stage: string;
  actor_employee_id: string;
  decision: "approve" | "reject";
  reason: string;
  created_at: string;
}

export interface ClaimVersion {
  version: number;
  reason: string;
  reason_tags: string[];
  client_name: string;
  reason_note: string;
  total: string;
  risk: RiskLevel;
  fast_path: boolean;
  no_invoice: boolean;
  status_at_submit: string;
  lines: ClaimLine[];
  approver_snapshot: {
    level1?: string | null;
    level2?: string | null;
    blocked?: boolean;
  };
  evidence_chain: string[];
  tool_trace?: ToolTraceEvent[];
  approvals: ApprovalRecord[];
  created_at: string;
}

export interface QuotaInfo {
  rank: string;
  year: string;
  single: string;
  annual: string;
  used: string;
  remaining: string;
}

export interface SummaryBucket {
  name: string;
  amount: string;
}

export interface MonthlyTrendBucket {
  month: string;
  amount: string;
  count: number;
  high_risk_amount: string;
}

export interface TeamMemberSummary {
  employee_id: string;
  employee_name: string;
  rank: string;
  total: string;
  claim_count: number;
  pending_count: number;
  approved_count: number;
  high_risk_count: number;
  no_invoice_count: number;
}

export interface TeamSummary {
  department_id: string;
  department_name: string;
  total: string;
  claim_count: number;
  high_risk_count: number;
  no_invoice_count: number;
  members: TeamMemberSummary[];
}

export interface DepartmentOption {
  id: string;
  name: string;
}

export interface SpendSummary {
  department: SummaryBucket[];
  category: SummaryBucket[];
  risk: SummaryBucket[];
  monthly?: MonthlyTrendBucket[];
  teams?: TeamSummary[];
  available_months?: string[];
  departments?: DepartmentOption[];
}

export interface ExportResult {
  count: number;
  items: Array<{
    id: string;
    version: number;
    employee_id: string;
    department: string;
    amount: string;
    currency: string;
    reason: string;
    approved_at: string;
  }>;
}

export interface AuditLogRow {
  id: string;
  actor: string;
  action: string;
  object_id: string;
  before: string;
  after: string;
  channel: string;
  created_at: string;
}

export interface BatchAuditSlice {
  slice_id: string;
  label: string;
  department_name: string;
  claim_count: number;
  total: string;
  high_risk_count: number;
  status: string;
  findings_count: number;
  latency_ms: number;
  error?: string;
}

export interface BatchAuditFinding {
  title: string;
  severity: "high" | "medium" | "low";
  category: string;
  department: string;
  description: string;
  claim_ids: string[];
  claim_count: number;
  involved_amount: string;
}

export interface BatchAuditReport {
  id: string;
  triggered_by: string;
  month: string;
  status: string;
  departments_scanned: number;
  claims_scanned: number;
  findings_count: number;
  summary: string;
  findings: BatchAuditFinding[];
  slices: BatchAuditSlice[];
  created_at: string;
}

export interface AdminUserRow {
  id: string;
  email: string;
  name: string;
  employee_id: string | null;
  roles: string[];
}

export interface EmployeeOption {
  id: string;
  name: string;
  department: string;
  rank: string;
}

export interface BindingCodeRow {
  id: string;
  employee_id: string;
  revoked: boolean;
}

export interface DelegateData {
  level1: string;
  finance: string;
  finance_delegate: string;
}

export type AdapterFlags = Record<string, boolean>;

export interface PolicyData {
  standards: Record<string, Record<string, string | null>>;
  no_invoice: Record<string, { single: string; annual: string }>;
  rules: Record<string, string | number>;
}

export interface LineFormInput {
  amount: string;
  spent_date: string;
  category: string;
  quantity: number;
  merchant: string;
  city: string;
  invoice_code: string;
  invoice_number: string;
  item_name: string;
  no_invoice: boolean;
  explanation: string;
  description: string;
  file_id: string;
}

export const REASON_TAGS = [
  "异地出差",
  "客户招待",
  "加班餐/交通",
  "日常办公采购",
  "团队建设",
  "项目外采",
  "培训/会议",
  "通讯/快递",
  "其他",
] as const;

export const CATEGORIES = ["餐饮", "交通", "差旅大交通", "住宿", "招待", "办公", "其他"] as const;

export const STATUS_LABELS: Record<string, string> = {
  draft: "草稿",
  checking: "风控检查中",
  need_info: "待补充",
  mgr_review: "待经理审批",
  fin_review: "待财务审核",
  approved: "已通过",
  rejected: "已驳回",
  archived: "已归档",
};

export const RISK_LABELS: Record<string, string> = {
  low: "低风险",
  medium: "中风险",
  high: "高风险",
};

export const RULE_LABELS: Record<string, string> = {
  investigation_threshold: "调查金额阈值（元）",
  hugging_ratio: "贴线比例",
  hugging_min_history: "贴线所需历史笔数",
  pattern_window_days: "模式统计天数",
  no_invoice_frequency_at: "无票频次阈值",
  similarity_medium_at: "相似票据分数阈值",
  split_min_count: "拆单最少笔数",
  split_min_ratio: "拆单金额比例",
  split_window_hours: "拆单时间窗（小时）",
};
