import { useEffect, useState } from "react";
import {
  BarChart3,
  CheckSquare,
  Database,
  FilePlus2,
  FileSpreadsheet,
  FileText,
  HelpCircle,
  KeyRound,
  LogOut,
  ScrollText,
  Search,
  Settings,
  Shield,
  Users,
  Wallet,
} from "lucide-react";
import { apiFetch, logout, onUnauthorized } from "./api/client";
import { AdminConsolePage } from "./pages/AdminConsolePage";
import { ApprovalQueuePage } from "./pages/ApprovalQueuePage";
import { AuditCenterPage } from "./pages/AuditCenterPage";
import { BatchAuditPage } from "./pages/BatchAuditPage";
import { ClaimDetailPage } from "./pages/ClaimDetailPage";
import { ClaimEditorPage } from "./pages/ClaimEditorPage";
import { ClaimSearchPage, type SearchPreset } from "./pages/ClaimSearchPage";
import { FinanceAnalyticsPage } from "./pages/FinanceAnalyticsPage";
import { LoginPage } from "./pages/LoginPage";
import { MyClaimsPage } from "./pages/MyClaimsPage";
import { PolicyAskPage } from "./pages/PolicyAskPage";
import type { Claim, UserProfile } from "./types";

type ViewId =
  | "mine"
  | "editor"
  | "detail"
  | "approvals"
  | "team_summary"
  | "search"
  | "finance"
  | "export"
  | "summary"
  | "audit"
  | "logs"
  | "batch_audit"
  | "ask"
  | "users"
  | "bindings"
  | "delegates"
  | "adapters"
  | "policy";

interface NavItem {
  id: ViewId;
  label: string;
  icon: JSX.Element;
}

export function App() {
  const [profile, setProfile] = useState<UserProfile | null>(null);
  const [view, setView] = useState<ViewId>("mine");
  const [fromView, setFromView] = useState<ViewId>("mine");
  const [detailId, setDetailId] = useState("");
  const [detailReadonly, setDetailReadonly] = useState(false);
  const [editingClaim, setEditingClaim] = useState<Claim | null>(null);
  const [searchPreset, setSearchPreset] = useState<SearchPreset | null>(null);
  const [ackError, setAckError] = useState("");

  useEffect(() => {
    onUnauthorized(() => {
      setProfile(null);
    });
    return () => onUnauthorized(null);
  }, []);

  if (!profile) {
    return (
      <LoginPage
        onSuccess={(p) => {
          const roles = new Set(p.roles || []);
          let landing: ViewId = "ask";
          if (roles.has("finance")) landing = "finance";
          else if (roles.has("manager")) landing = "approvals";
          else if (Boolean(p.employee_id)) landing = "mine";
          else if (roles.has("audit")) landing = "audit";
          else if (roles.has("admin")) landing = "users";
          setProfile(p);
          setView(landing);
          setFromView(landing);
        }}
      />
    );
  }

  const roles = new Set(profile.roles || []);
  const navItems: NavItem[] = [];
  const push = (item: NavItem) => {
    if (!navItems.some((x) => x.id === item.id)) navItems.push(item);
  };

  if (Boolean(profile.employee_id) && !roles.has("finance")) {
    push({ id: "mine", label: "我的报销", icon: <FileText size={16} /> });
    push({ id: "editor", label: "新建报销", icon: <FilePlus2 size={16} /> });
  }
  if (roles.has("manager")) {
    push({ id: "approvals", label: "待我审批", icon: <CheckSquare size={16} /> });
    if (!roles.has("finance")) {
      push({ id: "team_summary", label: "团队开销", icon: <BarChart3 size={16} /> });
    }
  }
  if (roles.has("finance")) {
    push({ id: "finance", label: "财务队列", icon: <Wallet size={16} /> });
    push({ id: "export", label: "付款清单", icon: <FileSpreadsheet size={16} /> });
    push({ id: "summary", label: "费用分布", icon: <BarChart3 size={16} /> });
  }
  if (roles.has("manager") || roles.has("finance") || (roles.has("audit") && !roles.has("admin"))) {
    push({ id: "search", label: "多条件检索", icon: <Search size={16} /> });
  }
  if (roles.has("audit")) {
    push({ id: "audit", label: "全部单据", icon: <Shield size={16} /> });
    push({ id: "logs", label: "审计日志", icon: <ScrollText size={16} /> });
  }
  if ((roles.has("audit") && !roles.has("admin")) || roles.has("finance")) {
    push({ id: "batch_audit", label: "T+1 批量审计", icon: <Shield size={16} /> });
  }
  if (Boolean(profile.employee_id) || !roles.has("admin")) {
    push({ id: "ask", label: "制度问答", icon: <HelpCircle size={16} /> });
  }
  if (roles.has("admin")) {
    push({ id: "users", label: "用户与角色", icon: <Users size={16} /> });
    push({ id: "bindings", label: "绑定码", icon: <KeyRound size={16} /> });
    push({ id: "delegates", label: "代理人", icon: <Users size={16} /> });
    push({ id: "adapters", label: "数据源", icon: <Database size={16} /> });
    push({ id: "policy", label: "制度参数", icon: <Settings size={16} /> });
  }

  async function acceptAcknowledgement() {
    setAckError("");
    try {
      await apiFetch("/api/auth/acknowledgement", { method: "POST" });
      setProfile((prev) => (prev ? { ...prev, acknowledged: true } : prev));
    } catch (err) {
      setAckError(err instanceof Error ? err.message : "确认失败");
    }
  }

  function openDetail(id: string, readonly: boolean, origin: ViewId) {
    setFromView(origin);
    setDetailId(id);
    setDetailReadonly(readonly);
    setView("detail");
  }

  function drillToEmployee(departmentId: string, employeeId: string, month: string) {
    setSearchPreset({ department_id: departmentId, employee: employeeId, month });
    setView("search");
  }

  return (
    <div className="app-shell">
      <aside className="sidebar">
        <div className="sidebar-brand">
          <div className="brand-mark">
            <Shield size={18} />
          </div>
          <div>
            <h1>澄川科技</h1>
            <small>ExpenseGuard v2</small>
          </div>
        </div>

        <nav className="nav-list">
          {navItems.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`nav-btn ${view === item.id ? "active" : ""}`}
              onClick={() => {
                if (item.id === "editor") setEditingClaim(null);
                if (item.id === "search") setSearchPreset(null);
                setView(item.id);
              }}
            >
              {item.icon}
              <span>{item.label}</span>
            </button>
          ))}
        </nav>

        <div className="user-panel">
          <div>
            <strong>{profile.name}</strong>
          </div>
          <div style={{ opacity: 0.8 }}>{profile.roles.join(" · ")}</div>
          {profile.department && <div style={{ opacity: 0.72 }}>{profile.department}</div>}
          <button
            type="button"
            className="logout-btn"
            onClick={() => {
              void logout();
              setProfile(null);
            }}
          >
            <LogOut size={14} /> 安全退出
          </button>
        </div>
      </aside>

      <main className="main-area">
        {view === "mine" && (
          <MyClaimsPage
            onOpenDetail={(id) => openDetail(id, false, "mine")}
            onNewClaim={() => {
              setEditingClaim(null);
              setView("editor");
            }}
          />
        )}
        {view === "editor" && (
          <ClaimEditorPage
            editingClaim={editingClaim}
            onSaved={(id) => {
              setEditingClaim(null);
              openDetail(id, false, "mine");
            }}
            onCancel={() => {
              setEditingClaim(null);
              setView("mine");
            }}
          />
        )}
        {view === "detail" && (
          <ClaimDetailPage
            claimId={detailId}
            profile={profile}
            readonly={detailReadonly}
            onBack={() => setView(fromView)}
            onEditClaim={(claim) => {
              setEditingClaim(claim);
              setView("editor");
            }}
          />
        )}
        {view === "approvals" && (
          <ApprovalQueuePage
            endpoint="/api/approvals"
            title="待我审批"
            onOpenDetail={(id) => openDetail(id, false, "approvals")}
          />
        )}
        {view === "team_summary" && (
          <FinanceAnalyticsPage
            mode="summary"
            endpoint="/api/team/summary"
            title="本团队月度开销与成员明细"
            allowDepartmentFilter={false}
            onDrillEmployee={drillToEmployee}
            onOpenDetail={(id) => openDetail(id, false, "team_summary")}
          />
        )}
        {view === "search" && (
          <ClaimSearchPage
            preset={searchPreset}
            onOpenDetail={(id) => openDetail(id, roles.has("audit") && !Boolean(profile.employee_id), "search")}
          />
        )}
        {view === "finance" && (
          <ApprovalQueuePage
            endpoint="/api/finance/queue"
            title="财务审核队列"
            onOpenDetail={(id) => openDetail(id, false, "finance")}
          />
        )}
        {view === "export" && <FinanceAnalyticsPage mode="export" />}
        {view === "summary" && (
          <FinanceAnalyticsPage
            mode="summary"
            endpoint="/api/finance/summary"
            title="全公司费用分布与月度开销观测"
            allowDepartmentFilter={true}
            onDrillEmployee={drillToEmployee}
            onOpenDetail={(id) => openDetail(id, false, "summary")}
          />
        )}
        {view === "audit" && (
          <AuditCenterPage mode="claims" onOpenDetail={(id) => openDetail(id, true, "audit")} />
        )}
        {view === "logs" && (
          <AuditCenterPage mode="logs" onOpenDetail={(id) => openDetail(id, true, "audit")} />
        )}
        {view === "batch_audit" && (
          <BatchAuditPage onOpenDetail={(id) => openDetail(id, roles.has("audit") && !Boolean(profile.employee_id), "batch_audit")} />
        )}
        {view === "ask" && <PolicyAskPage />}
        {(view === "users" ||
          view === "bindings" ||
          view === "delegates" ||
          view === "adapters" ||
          view === "policy") && <AdminConsolePage tab={view} />}
      </main>

      {profile.acknowledged === false && (
        <div className="modal-backdrop">
          <div className="modal-card" style={{ width: "min(480px, 100%)" }}>
            <h2 style={{ marginTop: 0 }}>零信任核验告知</h2>
            <p className="muted" style={{ fontSize: "0.95rem", lineHeight: 1.6 }}>
              本系统会对报销发票（XML/PDF/图片）、考勤、商旅订单与 CRM 拜访记录进行多源交叉核验；
              身份证号与银行卡号将在脱敏后展示及送入调查模型；财务导出清单仅做归档记录，不自动付款。
            </p>
            {ackError && <div className="error-box">{ackError}</div>}
            <button type="button" className="btn" onClick={() => void acceptAcknowledgement()}>
              我已了解，进入工作台
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
