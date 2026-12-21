import { env } from "@/lib/env";
import { ApiClientError } from "@/types/api";

interface RequestOptions extends Omit<RequestInit, "body"> {
  body?: unknown;
  skipAuthRefresh?: boolean;
  skipCsrf?: boolean;
}

const MUTATING_METHODS = new Set(["POST", "PUT", "PATCH", "DELETE"]);
const AUTH_NO_REFRESH_PATHS = new Set([
  "/api/v1/auth/login",
  "/api/v1/auth/register",
  "/api/v1/auth/refresh",
  "/api/v1/auth/logout",
]);

let inMemoryCsrfToken: string | null = null;
let refreshInFlight: Promise<boolean> | null = null;
let onUnauthorizedHandler: (() => void) | null = null;

export function registerUnauthorizedHandler(handler: (() => void) | null): void {
  onUnauthorizedHandler = handler;
}

export function clearClientCsrfCache(): void {
  inMemoryCsrfToken = null;
}

function readCookie(name: string): string | null {
  if (typeof document === "undefined" || !document.cookie) {
    return null;
  }
  const prefix = `${encodeURIComponent(name)}=`;
  const parts = document.cookie.split("; ");
  for (const part of parts) {
    if (part.startsWith(prefix)) {
      return decodeURIComponent(part.slice(prefix.length));
    }
  }
  return null;
}

async function ensureCsrfToken(): Promise<string> {
  const fromCookie = readCookie("opspilot_csrf");
  if (fromCookie) {
    inMemoryCsrfToken = fromCookie;
    return fromCookie;
  }
  if (inMemoryCsrfToken) {
    return inMemoryCsrfToken;
  }

  const response = await fetch(`${env.apiBaseUrl}/api/v1/auth/csrf`, {
    method: "GET",
    credentials: "include",
  });
  if (!response.ok) {
    throw new ApiClientError("Failed to obtain CSRF token.", response.status);
  }
  const data = (await response.json()) as { csrf_token: string };
  inMemoryCsrfToken = data.csrf_token;
  return data.csrf_token;
}

async function refreshAccessSession(): Promise<boolean> {
  if (refreshInFlight) {
    return refreshInFlight;
  }

  refreshInFlight = (async () => {
    try {
      const csrfToken = await ensureCsrfToken();
      const response = await fetch(`${env.apiBaseUrl}/api/v1/auth/refresh`, {
        method: "POST",
        credentials: "include",
        headers: {
          "X-CSRF-Token": csrfToken,
        },
      });
      if (!response.ok) {
        return false;
      }
      const updatedCookie = readCookie("opspilot_csrf");
      if (updatedCookie) {
        inMemoryCsrfToken = updatedCookie;
      }
      return true;
    } catch {
      return false;
    } finally {
      refreshInFlight = null;
    }
  })();

  return refreshInFlight;
}

async function parseErrorBody(response: Response): Promise<unknown> {
  const contentType = response.headers.get("content-type") ?? "";
  if (contentType.includes("application/json")) {
    return response.json().catch(() => undefined);
  }
  return response.text().catch(() => undefined);
}

function extractErrorInfo(
  status: number,
  details: unknown,
): { message: string; code?: string } {
  if (typeof details === "object" && details !== null && "detail" in details) {
    const rawDetail = (details as { detail: unknown }).detail;
    if (typeof rawDetail === "string") {
      return { message: rawDetail };
    }
    if (typeof rawDetail === "object" && rawDetail !== null && !Array.isArray(rawDetail)) {
      const detailObj = rawDetail as { message?: unknown; code?: unknown };
      const code = typeof detailObj.code === "string" ? detailObj.code : undefined;
      if (typeof detailObj.message === "string" && detailObj.message.trim()) {
        return { message: detailObj.message, code };
      }
    }
    if (Array.isArray(rawDetail)) {
      const messages = rawDetail
        .map((item) =>
          typeof item === "object" && item !== null && "msg" in item
            ? String((item as { msg: unknown }).msg)
            : null,
        )
        .filter((msg): msg is string => Boolean(msg));
      if (messages.length > 0) {
        return { message: messages.join(" ") };
      }
    }
  }
  return { message: `Request failed with status ${status}` };
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const normalizedPath = path.startsWith("/") ? path : `/${path}`;
  const url = `${env.apiBaseUrl}${normalizedPath}`;
  const method = (options.method ?? "GET").toUpperCase();

  const isFormData = typeof FormData !== "undefined" && options.body instanceof FormData;
  const headers = new Headers(options.headers);
  if (options.body !== undefined && !isFormData && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  if (!options.skipCsrf && MUTATING_METHODS.has(method) && !headers.has("X-CSRF-Token")) {
    const csrfToken = await ensureCsrfToken();
    headers.set("X-CSRF-Token", csrfToken);
  }

  const response = await fetch(url, {
    ...options,
    method,
    credentials: "include",
    headers,
    body:
      options.body === undefined
        ? undefined
        : isFormData
          ? (options.body as FormData)
          : JSON.stringify(options.body),
  });

  if (
    response.status === 401 &&
    !options.skipAuthRefresh &&
    !AUTH_NO_REFRESH_PATHS.has(normalizedPath)
  ) {
    const refreshed = await refreshAccessSession();
    if (refreshed) {
      return request<T>(normalizedPath, { ...options, skipAuthRefresh: true });
    }
    onUnauthorizedHandler?.();
  }

  if (!response.ok) {
    const details = await parseErrorBody(response);
    const { message, code } = extractErrorInfo(response.status, details);
    throw new ApiClientError(message, response.status, details, code);
  }

  const updatedCsrf = readCookie("opspilot_csrf");
  if (updatedCsrf) {
    inMemoryCsrfToken = updatedCsrf;
  }

  if (response.status === 204) {
    return undefined as T;
  }

  return (await response.json()) as T;
}

export const apiClient = {
  get<T>(path: string, init?: Omit<RequestOptions, "method" | "body">): Promise<T> {
    return request<T>(path, { ...init, method: "GET" });
  },
  post<T>(
    path: string,
    body?: unknown,
    init?: Omit<RequestOptions, "method" | "body">,
  ): Promise<T> {
    return request<T>(path, { ...init, method: "POST", body });
  },
  put<T>(
    path: string,
    body?: unknown,
    init?: Omit<RequestOptions, "method" | "body">,
  ): Promise<T> {
    return request<T>(path, { ...init, method: "PUT", body });
  },
  patch<T>(
    path: string,
    body?: unknown,
    init?: Omit<RequestOptions, "method" | "body">,
  ): Promise<T> {
    return request<T>(path, { ...init, method: "PATCH", body });
  },
  delete<T>(
    path: string,
    body?: unknown,
    init?: Omit<RequestOptions, "method" | "body">,
  ): Promise<T> {
    return request<T>(path, { ...init, method: "DELETE", body });
  },
};
