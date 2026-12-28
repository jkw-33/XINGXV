export type ApiErrorShape = {
  detail?: string;
  code?: string;
  message?: string;
  request_id?: string;
};

export class ApiError extends Error {
  readonly status: number;
  readonly code?: string;
  readonly requestId?: string;

  constructor(message: string, status: number, shape?: ApiErrorShape) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = shape?.code;
    this.requestId = shape?.request_id;
  }
}

async function parseError(response: Response): Promise<ApiError> {
  let shape: ApiErrorShape | undefined;
  try {
    shape = (await response.json()) as ApiErrorShape;
  } catch {
    shape = undefined;
  }
  const message = shape?.message ?? shape?.detail ?? `请求失败（${response.status}）`;
  return new ApiError(message, response.status, shape);
}

export async function apiFetch<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  headers.set("Accept", "application/json");
  if (init.body && !headers.has("Content-Type")) headers.set("Content-Type", "application/json");

  let response: Response;
  try {
    response = await fetch(`/api/v1${path}`, {
      ...init,
      headers,
      credentials: "same-origin",
      cache: "no-store",
      signal: init.signal ?? AbortSignal.timeout(8000),
    });
  } catch (error) {
    if (error instanceof DOMException && error.name === "AbortError") {
      throw new ApiError("请求超时或已取消，请稍后重试。", 408);
    }
    throw new ApiError("无法连接到本地 API，请检查服务是否启动。", 0);
  }

  if (!response.ok) throw await parseError(response);
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

export type HealthResponse = { status: string };
export type ModelConfig = {
  provider?: string;
  model?: string;
  embedding_dimensions?: number;
  key_configured?: boolean;
  [key: string]: unknown;
};

export const api = {
  health: (signal?: AbortSignal) => apiFetch<HealthResponse>("/health", { signal }),
  modelConfig: (signal?: AbortSignal) => apiFetch<ModelConfig>("/model/config", { signal }),
};
