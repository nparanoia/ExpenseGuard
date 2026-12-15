import { useCallback, useEffect, useState } from "react";
import { KeyRound, Save, ToggleLeft, ToggleRight, UserPlus } from "lucide-react";
import { apiFetch } from "../api/client";
import { CATEGORIES, RULE_LABELS } from "../types";
import type {
  AdapterFlags,
  AdminUserRow,
  BindingCodeRow,
  DelegateData,
  EmployeeOption,
  PolicyData,
} from "../types";

export type AdminTab = "users" | "bindings" | "delegates" | "adapters" | "policy";

const ADAPTER_NAMES: Record<string, string> = {
  invoice_verify: "发票查验接口",
  attendance: "考勤打卡",
  travel: "商旅订单",
  crm: "CRM 客户拜访",
  calendar: "企业日历",
};

export function AdminConsolePage({ tab }: { tab: AdminTab }) {
  const [users, setUsers] = useState<AdminUserRow[]>([]);
  const [employees, setEmployees] = useState<EmployeeOption[]>([]);
  const [codes, setCodes] = useState<BindingCodeRow[]>([]);
  const [delegates, setDelegates] = useState<DelegateData | null>(null);
  const [adapters, setAdapters] = useState<AdapterFlags | null>(null);
  const [policy, setPolicy] = useState<PolicyData | null>(null);

  const [newEmail, setNewEmail] = useState("");
  const [newName, setNewName] = useState("");
  const [newPwd, setNewPwd] = useState("demo-pass-2026");
  const [newEmpId, setNewEmpId] = useState("");
  const [newRoles, setNewRoles] = useState("employee");
  const [unlockEmail, setUnlockEmail] = useState("");
  const [bindEmpId, setBindEmpId] = useState("E012");
  const [issuedCode, setIssuedCode] = useState("");
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setError("");
    try {
      if (tab === "users") {
        const [u, e] = await Promise.all([
          apiFetch<AdminUserRow[]>("/api/admin/users"),
          apiFetch<EmployeeOption[]>("/api/admin/employees"),
        ]);
        setUsers(u);
        setEmployees(e);
      } else if (tab === "bindings") {
        const [c, e] = await Promise.all([
          apiFetch<BindingCodeRow[]>("/api/admin/binding-codes"),
          apiFetch<EmployeeOption[]>("/api/admin/employees"),
        ]);
        setCodes(c);
        setEmployees(e);
      } else if (tab === "delegates") {
        const [d, e] = await Promise.all([
          apiFetch<DelegateData>("/api/admin/delegates"),
          apiFetch<EmployeeOption[]>("/api/admin/employees"),
        ]);
        setDelegates(d);
        setEmployees(e);
      } else if (tab === "adapters") {
        setAdapters(await apiFetch<AdapterFlags>("/api/admin/adapters"));
      } else {
        setPolicy(await apiFetch<PolicyData>("/api/admin/policy"));
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取管理配置失败");
    }
  }, [tab]);

  useEffect(() => {
    setMsg("");
    void load();
  }, [load]);

  async function run(fn: () => Promise<void>) {
    setError("");
    setMsg("");
    setBusy(true);
    try {
      await fn();
    } catch (err) {
      setError(err instanceof Error ? err.message : "操作失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      {error && <div className="error-box">{error}</div>}
      {msg && <div className="info-box">{msg}</div>}

      {tab === "users" && (
        <div>
          <div className="page-header">
            <h2>用户与角色管理</h2>
          </div>
          <div className="card">
            <p className="muted" style={{ marginTop: 0 }}>
              管理员账号不绑定员工档案，也禁止查看任何业务报销明细与附件。
            </p>
            <div className="grid-2">
              <label className="field">
                邮箱
                <input value={newEmail} onChange={(e) => setNewEmail(e.target.value)} />
              </label>
              <label className="field">
                姓名
                <input value={newName} onChange={(e) => setNewName(e.target.value)} />
              </label>
              <label className="field">
                初始密码
                <input value={newPwd} onChange={(e) => setNewPwd(e.target.value)} />
              </label>
              <label className="field">
                关联员工档案
                <select value={newEmpId} onChange={(e) => setNewEmpId(e.target.value)}>
                  <option value="">不绑定</option>
                  {employees.map((p) => (
                    <option key={p.id} value={p.id}>
                      {p.id} {p.name}
                    </option>
                  ))}
                </select>
              </label>
            </div>
            <label className="field">
              角色（逗号分隔：employee, manager, finance, audit, admin）
              <input value={newRoles} onChange={(e) => setNewRoles(e.target.value)} />
            </label>
            <div className="btn-row">
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    if (!window.confirm("确认创建该系统账号？")) return;
                    await apiFetch("/api/admin/users", {
                      method: "POST",
                      body: JSON.stringify({
                        email: newEmail,
                        name: newName,
                        password: newPwd,
                        employee_id: newEmpId,
                        roles: newRoles
                          .split(",")
                          .map((r) => r.trim())
                          .filter(Boolean),
                        confirm: true,
                      }),
                    });
                    setNewEmail("");
                    setNewName("");
                    setMsg("账号已创建。");
                    await load();
                  })
                }
              >
                <UserPlus size={15} /> 创建账号
              </button>
            </div>
          </div>

          <div className="card">
            <h3 style={{ marginTop: 0 }}>解锁连续输错锁定的账号</h3>
            <div className="grid-2">
              <label className="field" style={{ marginTop: 0 }}>
                邮箱
                <input value={unlockEmail} onChange={(e) => setUnlockEmail(e.target.value)} />
              </label>
              <div className="btn-row" style={{ alignItems: "flex-end" }}>
                <button
                  type="button"
                  className="btn secondary"
                  disabled={busy}
                  onClick={() =>
                    void run(async () => {
                      await apiFetch("/api/admin/lockouts/clear", {
                        method: "POST",
                        body: JSON.stringify({ email: unlockEmail, confirm: true }),
                      });
                      setMsg(`已解锁 ${unlockEmail}`);
                    })
                  }
                >
                  确认解锁
                </button>
              </div>
            </div>
          </div>

          <div className="card">
            <table>
              <thead>
                <tr>
                  <th>邮箱</th>
                  <th>姓名</th>
                  <th>角色</th>
                  <th>关联员工</th>
                </tr>
              </thead>
              <tbody>
                {users.map((u) => (
                  <tr key={u.id}>
                    <td>{u.email}</td>
                    <td>{u.name}</td>
                    <td>{u.roles.join("、")}</td>
                    <td>{u.employee_id || "无档案"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === "bindings" && (
        <div>
          <div className="page-header">
            <h2>个人端设备绑定码管理</h2>
          </div>
          <div className="card">
            <label className="field" style={{ marginTop: 0 }}>
              选择员工发放绑定码
              <select value={bindEmpId} onChange={(e) => setBindEmpId(e.target.value)}>
                {employees.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.id} {p.name}（{p.department}）
                  </option>
                ))}
              </select>
            </label>
            <div className="btn-row">
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    if (!window.confirm("确认发放新绑定码？")) return;
                    const res = await apiFetch<{ code: string }>("/api/admin/binding-codes", {
                      method: "POST",
                      body: JSON.stringify({ employee_id: bindEmpId, confirm: true }),
                    });
                    setIssuedCode(res.code);
                    await load();
                  })
                }
              >
                <KeyRound size={15} /> 发放一次性绑定码
              </button>
            </div>
            {issuedCode && (
              <div className="error-box" style={{ marginTop: 12 }}>
                明文绑定码仅展示这一次，请立即复制：{issuedCode}
              </div>
            )}
          </div>

          <div className="card">
            <table>
              <thead>
                <tr>
                  <th>员工编号</th>
                  <th>状态</th>
                  <th>操作</th>
                </tr>
              </thead>
              <tbody>
                {codes.map((c) => (
                  <tr key={c.id}>
                    <td>{c.employee_id}</td>
                    <td>{c.revoked ? <span className="pill bad">已作废</span> : <span className="pill">有效</span>}</td>
                    <td>
                      {!c.revoked && (
                        <button
                          type="button"
                          className="btn warn sm"
                          disabled={busy}
                          onClick={() =>
                            void run(async () => {
                              if (!window.confirm("确认作废该绑定码？")) return;
                              await apiFetch(`/api/admin/binding-codes/${c.id}/revoke`, {
                                method: "POST",
                                body: JSON.stringify({ confirm: true }),
                              });
                              await load();
                            })
                          }
                        >
                          作废
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}

      {tab === "delegates" && delegates && (
        <div>
          <div className="page-header">
            <h2>审批代理人设置（实时生效）</h2>
          </div>
          <div className="card">
            <p className="muted" style={{ marginTop: 0 }}>
              运行时若一级审批人就是提交人或与财务冲突，仍会按职责分离（SoD）自动改派代理。
            </p>
            <label className="field">
              一级代理人
              <select
                value={delegates.level1}
                onChange={(e) => setDelegates({ ...delegates, level1: e.target.value })}
              >
                {employees.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.id} {p.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              默认财务审核人
              <select
                value={delegates.finance}
                onChange={(e) => setDelegates({ ...delegates, finance: e.target.value })}
              >
                {employees.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.id} {p.name}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              财务代理人
              <select
                value={delegates.finance_delegate}
                onChange={(e) => setDelegates({ ...delegates, finance_delegate: e.target.value })}
              >
                {employees.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.id} {p.name}
                  </option>
                ))}
              </select>
            </label>
            <div className="btn-row">
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    if (!window.confirm("确认更新代理人设置？")) return;
                    await apiFetch("/api/admin/delegates", {
                      method: "POST",
                      body: JSON.stringify({ ...delegates, confirm: true }),
                    });
                    setMsg("代理人设置已更新并立即生效。");
                  })
                }
              >
                <Save size={15} /> 保存代理人
              </button>
            </div>
          </div>
        </div>
      )}

      {tab === "adapters" && adapters && (
        <div>
          <div className="page-header">
            <h2>内网数据源 Adapter 开关（支持降级演练）</h2>
          </div>
          <div className="card">
            {Object.entries(ADAPTER_NAMES).map(([key, label]) => {
              const on = Boolean(adapters[key]);
              return (
                <div key={key} className="claim-item-top" style={{ padding: "10px 0", borderBottom: "1px solid var(--line)" }}>
                  <div>
                    <strong>{label}</strong>
                    <div className="muted">关闭后，Agent 工具集会自动裁剪对应查询工具，并标注未验证维度</div>
                  </div>
                  <button
                    type="button"
                    className={`btn ${on ? "secondary" : ""}`}
                    disabled={busy}
                    onClick={() =>
                      void run(async () => {
                        if (!window.confirm(`确认${on ? "关闭" : "开启"} ${label}？`)) return;
                        const next = await apiFetch<AdapterFlags>(`/api/admin/adapters/${key}`, {
                          method: "POST",
                          body: JSON.stringify({ enabled: !on, confirm: true }),
                        });
                        setAdapters(next);
                        setMsg(`${label} 已${!on ? "开启" : "关闭"}`);
                      })
                    }
                  >
                    {on ? <ToggleRight size={17} /> : <ToggleLeft size={17} />}
                    {on ? "已开启 · 点击关闭" : "已关闭 · 点击开启"}
                  </button>
                </div>
              );
            })}
          </div>
        </div>
      )}

      {tab === "policy" && policy && (
        <div>
          <div className="page-header">
            <h2>费用标准与风控参数配置</h2>
          </div>
          <div className="card">
            <p className="muted" style={{ marginTop: 0 }}>
              保存后影响新提交单据与制度问答接口；员工职级的“招待”保持禁用。
            </p>
            <table>
              <thead>
                <tr>
                  <th>职级</th>
                  {CATEGORIES.map((cat) => (
                    <th key={cat}>{cat}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {Object.keys(policy.standards).map((rank) => (
                  <tr key={rank}>
                    <td>
                      <strong>{rank}</strong>
                    </td>
                    {CATEGORIES.map((cat) => {
                      const val = policy.standards[rank][cat];
                      return (
                        <td key={cat}>
                          {val === null ? (
                            <span className="pill bad">禁用</span>
                          ) : (
                            <input
                              style={{ width: 88, padding: "5px 8px" }}
                              value={val}
                              onChange={(e) =>
                                setPolicy({
                                  ...policy,
                                  standards: {
                                    ...policy.standards,
                                    [rank]: { ...policy.standards[rank], [cat]: e.target.value },
                                  },
                                })
                              }
                            />
                          )}
                        </td>
                      );
                    })}
                  </tr>
                ))}
              </tbody>
            </table>

            <h3 style={{ marginTop: 18 }}>无票特批限额（元）</h3>
            <div className="grid-2">
              {Object.keys(policy.no_invoice).map((rank) => (
                <div key={rank} className="tl-item">
                  <strong>{rank}</strong>
                  <div className="grid-2">
                    <label className="field">
                      单次上限
                      <input
                        value={policy.no_invoice[rank].single}
                        onChange={(e) =>
                          setPolicy({
                            ...policy,
                            no_invoice: {
                              ...policy.no_invoice,
                              [rank]: { ...policy.no_invoice[rank], single: e.target.value },
                            },
                          })
                        }
                      />
                    </label>
                    <label className="field">
                      年度上限
                      <input
                        value={policy.no_invoice[rank].annual}
                        onChange={(e) =>
                          setPolicy({
                            ...policy,
                            no_invoice: {
                              ...policy.no_invoice,
                              [rank]: { ...policy.no_invoice[rank], annual: e.target.value },
                            },
                          })
                        }
                      />
                    </label>
                  </div>
                </div>
              ))}
            </div>

            <h3 style={{ marginTop: 18 }}>风控统计阈值参数</h3>
            <div className="grid-3">
              {Object.keys(policy.rules).map((key) => (
                <label key={key} className="field">
                  {RULE_LABELS[key] || key}
                  <input
                    value={String(policy.rules[key])}
                    onChange={(e) =>
                      setPolicy({
                        ...policy,
                        rules: { ...policy.rules, [key]: e.target.value },
                      })
                    }
                  />
                </label>
              ))}
            </div>

            <div className="btn-row">
              <button
                type="button"
                className="btn"
                disabled={busy}
                onClick={() =>
                  void run(async () => {
                    if (!window.confirm("确认保存制度参数变更？")) return;
                    await apiFetch("/api/admin/policy", {
                      method: "POST",
                      body: JSON.stringify({ confirm: true, ...policy }),
                    });
                    setMsg("制度参数已保存。之后新提交的单据及制度问答均按新参数运行。");
                  })
                }
              >
                <Save size={15} /> 确认保存制度参数
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
