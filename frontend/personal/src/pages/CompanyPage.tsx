import { useCallback, useEffect, useState, type FormEvent } from "react";
import { Building2, CheckCircle2, Plus } from "lucide-react";
import { apiFetch } from "../api/client";
import type { EndpointItem } from "../types";

export function CompanyPage() {
  const [endpoints, setEndpoints] = useState<EndpointItem[]>([]);
  const [bindUrl, setBindUrl] = useState("http://127.0.0.1:8002");
  const [bindCode, setBindCode] = useState("");
  const [newName, setNewName] = useState("另一家公司");
  const [newUrl, setNewUrl] = useState("http://127.0.0.1:8002");
  const [newCode, setNewCode] = useState("");
  const [msg, setMsg] = useState("");
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(async () => {
    setError("");
    try {
      setEndpoints(await apiFetch<EndpointItem[]>("/api/endpoints"));
    } catch (err) {
      setError(err instanceof Error ? err.message : "读取绑定端点失败");
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  async function handleActivate(id: string) {
    setError("");
    setMsg("");
    setBusy(true);
    try {
      await apiFetch(`/api/endpoints/${id}/activate`, {
        method: "POST",
        body: JSON.stringify({ confirm: true }),
      });
      await load();
      setMsg("已切换当前生效企业端点（仅影响后续新上报）。");
    } catch (err) {
      setError(err instanceof Error ? err.message : "切换失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleSaveBinding(event: FormEvent) {
    event.preventDefault();
    setError("");
    setMsg("");
    setBusy(true);
    try {
      await apiFetch("/api/binding", {
        method: "PUT",
        body: JSON.stringify({ base_url: bindUrl, code: bindCode }),
      });
      setBindCode("");
      await load();
      setMsg("已保存默认绑定。若绑定码填写错误，在真正上报时企业端会拒绝。");
    } catch (err) {
      setError(err instanceof Error ? err.message : "保存绑定失败");
    } finally {
      setBusy(false);
    }
  }

  async function handleAddEndpoint(event: FormEvent) {
    event.preventDefault();
    setError("");
    setMsg("");
    setBusy(true);
    try {
      await apiFetch("/api/endpoints", {
        method: "POST",
        body: JSON.stringify({ name: newName, base_url: newUrl, code: newCode, confirm: true }),
      });
      setNewCode("");
      await load();
      setMsg("已添加并切换至新企业端点。");
    } catch (err) {
      setError(err instanceof Error ? err.message : "添加端点失败");
    } finally {
      setBusy(false);
    }
  }

  return (
    <div>
      {error && <div className="error-box">{error}</div>}
      {msg && <div className="info-box">{msg}</div>}

      <div className="card" style={{ marginTop: 0 }}>
        <h2 style={{ margin: "0 0 8px", fontSize: "1.05rem", display: "flex", alignItems: "center", gap: 6 }}>
          <Building2 size={17} /> 已绑定企业端（同一时间仅 1 个激活）
        </h2>
        {endpoints.map((ep) => (
          <div
            key={ep.id}
            style={{
              padding: "10px 0",
              borderBottom: "1px solid var(--line)",
            }}
          >
            <div className="row-between">
              <strong>{ep.name}</strong>
              {ep.active ? (
                <span className="pill">
                  <CheckCircle2 size={12} /> 使用中
                </span>
              ) : (
                ep.id !== "default" && (
                  <button
                    type="button"
                    className="btn secondary mini"
                    disabled={busy}
                    onClick={() => void handleActivate(ep.id)}
                  >
                    切换使用
                  </button>
                )
              )}
            </div>
            <div className="muted" style={{ marginTop: 4 }}>
              {ep.base_url} · 绑定码尾号 {ep.code_last4}
            </div>
          </div>
        ))}
      </div>

      <form className="card" onSubmit={handleSaveBinding}>
        <h3 style={{ marginTop: 0 }}>更新当前企业绑定码</h3>
        <label className="field">
          企业端地址
          <input value={bindUrl} onChange={(e) => setBindUrl(e.target.value)} />
        </label>
        <label className="field">
          员工绑定码
          <input value={bindCode} onChange={(e) => setBindCode(e.target.value)} placeholder="如 dev-bind-E012" />
        </label>
        <button className="btn" type="submit" disabled={busy}>
          保存默认绑定
        </button>
      </form>

      <form className="card" onSubmit={handleAddEndpoint}>
        <h3 style={{ marginTop: 0 }}>新增并切换另一家企业端点</h3>
        <label className="field">
          名称
          <input value={newName} onChange={(e) => setNewName(e.target.value)} />
        </label>
        <label className="field">
          企业端地址
          <input value={newUrl} onChange={(e) => setNewUrl(e.target.value)} />
        </label>
        <label className="field">
          员工绑定码
          <input value={newCode} onChange={(e) => setNewCode(e.target.value)} />
        </label>
        <button className="btn secondary" type="submit" disabled={busy}>
          <Plus size={15} /> 添加并设为当前上报目标
        </button>
      </form>
    </div>
  );
}
