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

export async function authSubmit(
  mode: "login" | "register",
  payload: { email: string; password: string; name?: string }
): Promise<{ token: string; refresh_token: string; email: string }> {
  const body = await apiFetch<{ token: string; refresh_token: string; email: string }>(
    mode === "register" ? "/api/auth/register" : "/api/auth/login",
    {
      method: "POST",
      body: JSON.stringify(payload),
    }
  );
  setTokens(body.token, body.refresh_token || "");
  return body;
}

export async function logout(): Promise<void> {
  const current = refreshToken;
  clearTokens();
  if (!current) return;
  try {
    await fetch("/api/auth/logout", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ refresh_token: current }),
    });
  } catch {
    // 忽略网络错误
  }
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
