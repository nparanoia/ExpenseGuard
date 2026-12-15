export interface LedgerItem {
  id: string;
  amount: string;
  spent_date: string;
  category: string;
  merchant: string;
  note: string;
  city: string;
  invoice_number: string;
  invoice_code: string;
  item_name: string;
  trust: "L1" | "L2" | "L3";
  source: string;
  source_label: string;
  attachment: string;
  attachment_filename: string;
  no_invoice: boolean;
  explanation: string;
  locked: boolean;
  claim_id: string | null;
  reportable: boolean;
}

export interface ReportRecord {
  report_id: string;
  claim_id: string | null;
  status: string;
  reason: string;
  reject_reason: string;
  summary: string;
}

export interface EndpointItem {
  id: string;
  name: string;
  base_url: string;
  code_last4: string;
  active: boolean;
}

export interface ImportSource {
  source: string;
  label: string;
}

export const CATEGORIES = ["餐饮", "交通", "差旅大交通", "住宿", "招待", "办公", "其他", "生活"] as const;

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
