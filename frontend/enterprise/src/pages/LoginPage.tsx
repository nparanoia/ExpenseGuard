import { useState, type FormEvent } from "react";
import { Shield } from "lucide-react";
import { login } from "../api/client";
import type { UserProfile } from "../types";

const DEMO_ACCOUNTS = [
  { label: "员工 E012", email: "e012@example.com" },
  { label: "经理 E010", email: "e010@example.com" },
  { label: "财务 E003", email: "e003@example.com" },
  { label: "审计 Auditor", email: "auditor@example.com" },
  { label: "管理员 Admin", email: "admin@example.com" },
];

export function LoginPage({ onSuccess }: { onSuccess: (profile: UserProfile) => void }) {
  const [email, setEmail] = useState("e012@example.com");
  const [password, setPassword] = useState("demo-pass-2026");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setError("");
    setLoading(true);
    try {
      const body = await login(email, password);
      onSuccess(body.profile);
    } catch (err) {
      setError(err instanceof Error ? err.message : "登录失败");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="login-shell">
      <form className="login-card" onSubmit={handleSubmit}>
        <div className="brand-row">
          <div className="brand-mark">
            <Shield size={20} />
          </div>
          <div>
            <h1 style={{ margin: 0, fontSize: "1.3rem" }}>澄川科技 · ExpenseGuard</h1>
            <div className="muted">企业零信任报销风控与 Agent 调查工作台</div>
          </div>
        </div>

        <div className="demo-grid">
          {DEMO_ACCOUNTS.map((acc) => (
            <button
              key={acc.email}
              type="button"
              className={`chip ${email === acc.email ? "active" : ""}`}
              onClick={() => {
                setEmail(acc.email);
                setPassword("demo-pass-2026");
              }}
            >
              {acc.label}
            </button>
          ))}
        </div>

        <label className="field">
          邮箱
          <input value={email} onChange={(e) => setEmail(e.target.value)} autoComplete="username" />
        </label>
        <label className="field">
          密码
          <input
            type="password"
            value={password}
            onChange={(e) => setPassword(e.target.value)}
            autoComplete="current-password"
          />
        </label>

        {error && (
          <div className="error-box" style={{ marginTop: 12, marginBottom: 0 }}>
            {error}
          </div>
        )}

        <div className="btn-row">
          <button className="btn" type="submit" disabled={loading} style={{ width: "100%" }}>
            {loading ? "登录验证中…" : "登录工作台"}
          </button>
        </div>
      </form>
    </div>
  );
}
