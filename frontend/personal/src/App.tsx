import { useEffect, useState } from "react";
import { BookOpen, Building2, Clock, LogOut, PlusCircle, Send } from "lucide-react";
import { logout, onUnauthorized } from "./api/client";
import { AuthPage } from "./pages/AuthPage";
import { CompanyPage } from "./pages/CompanyPage";
import { EditItemPage } from "./pages/EditItemPage";
import { HistoryPage } from "./pages/HistoryPage";
import { LedgerPage } from "./pages/LedgerPage";
import { ReportPage } from "./pages/ReportPage";
import type { LedgerItem } from "./types";

type TabId = "ledger" | "edit" | "report" | "history" | "company";

const TITLES: Record<TabId, string> = {
  ledger: "个人账本",
  edit: "记一笔 / 传凭证",
  report: "批量上报企业",
  history: "上报进度",
  company: "企业绑定",
};

export function App() {
  const [userEmail, setUserEmail] = useState("");
  const [tab, setTab] = useState<TabId>("ledger");
  const [editing, setEditing] = useState<LedgerItem | null>(null);
  const [resumeReportId, setResumeReportId] = useState("");

  useEffect(() => {
    onUnauthorized(() => setUserEmail(""));
    return () => onUnauthorized(null);
  }, []);

  if (!userEmail) {
    return (
      <AuthPage
        onSuccess={(email) => {
          setUserEmail(email);
          setTab("ledger");
        }}
      />
    );
  }

  return (
    <div>
      <div className="screen">
        <div className="topbar">
          <div>
            <h1>{TITLES[tab]}</h1>
            <div className="muted">{userEmail}</div>
          </div>
          <button
            type="button"
            className="btn secondary mini"
            onClick={() => {
              void logout();
              setUserEmail("");
            }}
          >
            <LogOut size={14} /> 退出登录
          </button>
        </div>

        {tab === "ledger" && (
          <LedgerPage
            onEdit={(item) => {
              setEditing(item);
              setTab("edit");
            }}
            onAddNew={() => {
              setEditing(null);
              setTab("edit");
            }}
          />
        )}
        {tab === "edit" && (
          <EditItemPage
            editing={editing}
            onSaved={() => {
              setEditing(null);
              setTab("ledger");
            }}
          />
        )}
        {tab === "report" && (
          <ReportPage
            resumeReportId={resumeReportId}
            onClearResume={() => setResumeReportId("")}
          />
        )}
        {tab === "history" && (
          <HistoryPage
            onResume={(reportId) => {
              setResumeReportId(reportId);
              setTab("report");
            }}
          />
        )}
        {tab === "company" && <CompanyPage />}
      </div>

      <nav className="bottom-nav">
        <button
          type="button"
          className={tab === "ledger" ? "on" : ""}
          onClick={() => {
            setEditing(null);
            setResumeReportId("");
            setTab("ledger");
          }}
        >
          <BookOpen size={18} /> 账本
        </button>
        <button
          type="button"
          className={tab === "edit" ? "on" : ""}
          onClick={() => {
            setEditing(null);
            setResumeReportId("");
            setTab("edit");
          }}
        >
          <PlusCircle size={18} /> 记账
        </button>
        <button
          type="button"
          className={tab === "report" ? "on" : ""}
          onClick={() => {
            setEditing(null);
            setTab("report");
          }}
        >
          <Send size={18} /> 上报
        </button>
        <button
          type="button"
          className={tab === "history" ? "on" : ""}
          onClick={() => {
            setEditing(null);
            setResumeReportId("");
            setTab("history");
          }}
        >
          <Clock size={18} /> 记录
        </button>
        <button
          type="button"
          className={tab === "company" ? "on" : ""}
          onClick={() => {
            setEditing(null);
            setResumeReportId("");
            setTab("company");
          }}
        >
          <Building2 size={18} /> 公司
        </button>
      </nav>
    </div>
  );
}
