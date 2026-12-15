import type { UserProfile } from "../types";

let accessToken = "";
let refreshToken = "";
let refreshPromise: Promise<boolean> | null = null;
let unauthorizedHandler: (() => void) | null = null;

export function setTokens(token: string, refresh = ""): void {
  accessToken = token;
  refreshToken = refresh;
}

export function clearTokens(): void {
  accessToken = "";
  refreshToken = "";
}

export function onUnauthorized(handler: (() => void) | null): void {
  unauthorizedHandler = handler;
}

async function tryRefreshToken(): Promise<boolean> {
  if (!refreshToken) return false;
  if (!refreshPromise) {
    refreshPromise = fetch("/api/auth/refresh", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: refreshToken }),
    })
      .then(async (res) => {
        if (!res.ok) return false;
        const body = (await res.json().catch(() => ({}))) as {
          token?: string;
          refresh_token?: string;
        };
        if (!body.token) return false;
        accessToken = body.token;
        if (body.refresh_token) refreshToken = body.refresh_token;
        return true;
      })
      .catch(() => false)
      .finally(() => {
        refreshPromise = null;
      });
  }
  return refreshPromise;
}

async function rawFetch(path: string, options: RequestInit = {}, retried = false): Promise<Response> {
  const headers: Record<string, string> = {
    "Content-Type": "application/json",
    ...(accessToken ? { Authorization: `Bearer ${accessToken}` } : {}),
    ...((options.headers as Record<string, string> | undefined) || {}),
  };
  const response = await fetch(path, { ...options, headers });
  if (response.status === 401 && !retried && !path.startsWith("/api/auth/")) {
    const refreshed = await tryRefreshToken();
    if (refreshed) {
      return rawFetch(path, options, true);
    }
    clearTokens();
    unauthorizedHandler?.();
  }
  return response;
}

export async function apiFetch<T>(path: string, options: RequestInit = {}): Promise<T> {
  const response = await rawFetch(path, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const msg = typeof body?.detail === "string" ? body.detail : "请求失败";
    throw new Error(msg);
  }
  return body as T;
}

export async function apiFetchWithTotal<T>(
  path: string,
  options: RequestInit = {}
): Promise<{ items: T; total: number }> {
  const response = await rawFetch(path, options);
  const body = await response.json().catch(() => ({}));
  if (!response.ok) {
    const msg = typeof body?.detail === "string" ? body.detail : "请求失败";
    throw new Error(msg);
  }
  const totalHeader = response.headers.get("X-Total-Count");
  const total = totalHeader ? Number(totalHeader) : Array.isArray(body) ? body.length : 0;
  return { items: body as T, total };
}

export async function streamSSE(
  path: string,
  onEvent: (event: string, data: Record<string, unknown>) => void,
  signal: AbortSignal
): Promise<void> {
  const response = await rawFetch(path, {
    method: "GET",
    headers: { Accept: "text/event-stream" },
    signal,
  });
  if (!response.ok || !response.body) {
    const body = await response.json().catch(() => ({}));
    const msg = typeof body?.detail === "string" ? body.detail : "实时流连接失败";
    throw new Error(msg);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";

  while (!signal.aborted) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let splitIdx = buffer.indexOf("\n\n");
    while (splitIdx !== -1) {
      const rawBlock = buffer.slice(0, splitIdx);
      buffer = buffer.slice(splitIdx + 2);
      let eventName = "message";
      const dataLines: string[] = [];
      for (const line of rawBlock.split(/\r?\n/)) {
        if (line.startsWith("event:")) {
          eventName = line.slice(6).trim();
        } else if (line.startsWith("data:")) {
          dataLines.push(line.slice(5).trim());
        }
      }
      if (dataLines.length > 0) {
        try {
          const parsed = JSON.parse(dataLines.join("\n")) as Record<string, unknown>;
          onEvent(eventName, parsed);
        } catch {
          // 忽略非 JSON 心跳或格式不完整片段
        }
      }
      splitIdx = buffer.indexOf("\n\n");
    }
  }
}

export async function login(
  email: string,
  password: string
): Promise<{ token: string; refresh_token: string; profile: UserProfile }> {
  const body = await apiFetch<{ token: string; refresh_token: string; profile: UserProfile }>(
    "/api/auth/login",
    {
      method: "POST",
      body: JSON.stringify({ email, password }),
    }
  );
  setTokens(body.token, body.refresh_token || "");
  return body;
}

export async function logout(): Promise<void> {
  const currentRefresh = refreshToken;
  clearTokens();
  if (!currentRefresh) return;
  try {
    await fetch("/api/auth/logout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: currentRefresh }),
    });
  } catch {
    // 登出清理失败不影响本地退出
  }
}

export async function fetchFileBlob(fileId: string): Promise<{ blob: Blob; contentType: string }> {
  const path = `/api/files/${encodeURIComponent(fileId)}`;
  const response = await rawFetch(path, { headers: {} });
  if (!response.ok) {
    const body = await response.json().catch(() => ({}));
    throw new Error(typeof body?.detail === "string" ? body.detail : "读取附件失败");
  }
  const blob = await response.blob();
  return {
    blob,
    contentType: response.headers.get("Content-Type") || blob.type || "application/octet-stream",
  };
}

export function fileToBase64(file: File): Promise<string> {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const raw = String(reader.result || "");
      const idx = raw.indexOf(",");
      resolve(idx >= 0 ? raw.slice(idx + 1) : raw);
    };
    reader.onerror = () => reject(new Error("读取本地文件失败"));
    reader.readAsDataURL(file);
  });
}
