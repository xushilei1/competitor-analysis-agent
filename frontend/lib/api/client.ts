/**
 * 前端 API 客户端：所有后端调用统一经由此文件（设计文档 §9）。
 * 错误响应统一为 { error: { code, message, details, request_id } }。
 */

import type {
  DiscoverResponse,
  HistoryResponse,
  JobCreatePayload,
  JobCreateResponse,
  JobStatus,
  LinkUpdateResponse,
  ProductInput,
  ReportResponse,
  ResolveResponse,
} from "./types";

// 默认同源：浏览器请求 /api/v1/*，由 Next rewrites 转发到本机后端（见 next.config.ts）。
// 如需浏览器直连后端（跨域），可设置 NEXT_PUBLIC_API_BASE_URL，并在后端配置 CORS_ALLOW_ORIGINS。
export const API_BASE_URL = process.env.NEXT_PUBLIC_API_BASE_URL ?? "";

export type ErrorEnvelope = {
  error: {
    code: string;
    message: string;
    details?: Record<string, unknown>;
    request_id?: string | null;
  };
};

export class ApiError extends Error {
  readonly code: string;
  readonly status: number;
  readonly details: Record<string, unknown>;
  readonly requestId: string | null;

  constructor(params: {
    code: string;
    message: string;
    status: number;
    details?: Record<string, unknown>;
    requestId?: string | null;
  }) {
    super(params.message);
    this.name = "ApiError";
    this.code = params.code;
    this.status = params.status;
    this.details = params.details ?? {};
    this.requestId = params.requestId ?? null;
  }
}

function isErrorEnvelope(value: unknown): value is ErrorEnvelope {
  if (typeof value !== "object" || value === null) return false;
  const error = (value as { error?: unknown }).error;
  return (
    typeof error === "object" &&
    error !== null &&
    typeof (error as { code?: unknown }).code === "string"
  );
}

export async function apiFetch<T>(
  path: string,
  init: RequestInit = {},
): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.body && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }

  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      ...init,
      headers,
      credentials: "include",
    });
  } catch {
    throw new ApiError({
      code: "ERR_NETWORK",
      message: "无法连接服务，请检查网络后重试",
      status: 0,
    });
  }

  if (response.status === 204) {
    return undefined as T;
  }

  const payload: unknown = await response.json().catch(() => null);
  if (!response.ok) {
    if (isErrorEnvelope(payload)) {
      throw new ApiError({
        code: payload.error.code,
        message: payload.error.message,
        status: response.status,
        details: payload.error.details,
        requestId: payload.error.request_id,
      });
    }
    throw new ApiError({
      code: "ERR_UNKNOWN",
      message: "请求失败，请稍后重试",
      status: response.status,
    });
  }
  return payload as T;
}

// ------------------------------------------------------------------ 业务接口

export function resolveProduct(query: string): Promise<ResolveResponse> {
  return apiFetch<ResolveResponse>("/api/v1/products/resolve", {
    method: "POST",
    body: JSON.stringify({ query }),
  });
}

export function discoverCompetitors(product: ProductInput): Promise<DiscoverResponse> {
  return apiFetch<DiscoverResponse>("/api/v1/competitors/discover", {
    method: "POST",
    body: JSON.stringify({ product }),
  });
}

export function validateCompetitor(
  url: string,
): Promise<{ url: string; title: string | null }> {
  return apiFetch<{ url: string; title: string | null }>(
    "/api/v1/competitors/validate",
    {
      method: "POST",
      body: JSON.stringify({ url }),
    },
  );
}

export function createJob(
  payload: JobCreatePayload,
  idempotencyKey: string,
): Promise<JobCreateResponse> {
  return apiFetch<JobCreateResponse>("/api/v1/jobs", {
    method: "POST",
    headers: { "Idempotency-Key": idempotencyKey },
    body: JSON.stringify(payload),
  });
}

export function getJob(jobToken: string): Promise<JobStatus> {
  return apiFetch<JobStatus>(`/api/v1/jobs/${encodeURIComponent(jobToken)}`);
}

export function cancelJob(jobToken: string): Promise<{ status: string }> {
  return apiFetch<{ status: string }>(
    `/api/v1/jobs/${encodeURIComponent(jobToken)}/cancel`,
    { method: "POST" },
  );
}

export function getReport(accessToken: string): Promise<ReportResponse> {
  return apiFetch<ReportResponse>(
    `/api/v1/reports/${encodeURIComponent(accessToken)}`,
  );
}

export function getHistory(): Promise<HistoryResponse> {
  return apiFetch<HistoryResponse>("/api/v1/me/reports");
}

export function deleteReport(
  accessToken: string,
  manageToken: string,
): Promise<void> {
  return apiFetch<void>(`/api/v1/reports/${encodeURIComponent(accessToken)}`, {
    method: "DELETE",
    headers: { "X-Manage-Token": manageToken },
  });
}

export function rerunReport(
  accessToken: string,
  manageToken: string,
  idempotencyKey: string,
): Promise<{ job_token: string | null; status: string; duplicate: boolean }> {
  return apiFetch<{ job_token: string | null; status: string; duplicate: boolean }>(
    `/api/v1/reports/${encodeURIComponent(accessToken)}/rerun`,
    {
      method: "POST",
      headers: {
        "X-Manage-Token": manageToken,
        "Idempotency-Key": idempotencyKey,
      },
    },
  );
}

export function updateReportLink(
  accessToken: string,
  manageToken: string,
  payload: {
    expires_at?: string | null;
    regenerate_access_link?: boolean;
    revoke?: boolean;
  },
): Promise<LinkUpdateResponse> {
  return apiFetch<LinkUpdateResponse>(
    `/api/v1/reports/${encodeURIComponent(accessToken)}`,
    {
      method: "PATCH",
      headers: { "X-Manage-Token": manageToken },
      body: JSON.stringify(payload),
    },
  );
}

export function switchReportLanguage(
  accessToken: string,
  language: "zh" | "en",
  manageToken?: string | null,
): Promise<ReportResponse> {
  const headers: Record<string, string> = {};
  if (manageToken) headers["X-Manage-Token"] = manageToken;
  return apiFetch<ReportResponse>(
    `/api/v1/reports/${encodeURIComponent(accessToken)}/language`,
    {
      method: "POST",
      headers,
      body: JSON.stringify({ language }),
    },
  );
}

export function reportExportUrl(
  accessToken: string,
  format: "md" | "json" | "pdf",
): string {
  return `${API_BASE_URL}/api/v1/reports/${encodeURIComponent(accessToken)}/export?format=${format}`;
}

export function jobEventsUrl(jobToken: string): string {
  return `${API_BASE_URL}/api/v1/jobs/${encodeURIComponent(jobToken)}/events`;
}
