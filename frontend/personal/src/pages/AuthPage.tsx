import { useState, type FormEvent } from "react";
import { Wallet } from "lucide-react";
import { authSubmit } from "../api/client";

export function AuthPage({ onSuccess }: { onSuccess: (email: string) => void }) {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [name, setName] = useState("");
  const [email, setEmail] = useState("personal@example.com");
  const [password, setPassword] = useState("demo-pass-2026");
  const [error, setError] = useState("");
  const [loading, setLoading] = useState(false);

  async function handleSubmit(event: FormEvent) {
    event.preventDefault();
    setError("");
    setLoading(true);
    try {
      const body = await authSubmit(mode, { email, password, name });
      onSuccess(body.email);
    } catch (err) {
      setError(err instanceof Error ? err.message : "认证失败");
    } finally {
      setLoading(false);
    }
  }

  return (
    <div className="screen">
      <div className="hero-card">
        <div className="row-between">
          <div>
            <h1 style={{ margin: 0, fontSize: "1.3rem" }}>个人账本 · ExpenseGuard</h1>
            <small style={{ opacity: 0.85 }}>与企业库完全隔离 · 标准协议按需上报</small>
          </div>
          <Wallet size={28} />
        </div>
      </div>

      <div className="tabs">
        <button
          type="button"
          className={`chip ${mode === "login" ? "on" : ""}`}
          onClick={() => setMode("login")}
        >
          登录账本
        </button>
        <button
          type="button"
          className={`chip ${mode === "register" ? "on" : ""}`}
          onClick={() => setMode("register")}
        >
          注册新账号
        </button>
      </div>

      <form className="card" onSubmit={handleSubmit}>
        <p className="muted" style={{ marginTop: 0 }}>
          演示账号：personal@example.com / demo-pass-2026
        </p>
        {mode === "register" && (
          <label className="field">
            姓名
            <input value={name} onChange={(e) => setName(e.target.value)} />
          </label>
        )}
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
        {error && <div className="error-box">{error}</div>}
        <button className="btn" type="submit" disabled={loading}>
          {loading ? "请稍候…" : mode === "login" ? "进入个人账本" : "注册并进入"}
        </button>
      </form>
    </div>
  );
}
