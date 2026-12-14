/**
 * The single place where the frontend talks to the FastAPI backend.
 *
 * - Adds the per-launch API token to every request automatically.
 * - Keeps the token in memory only (never localStorage/sessionStorage), so it
 *   disappears when the window closes.
 * - Turns the backend's standard error format into an `ApiError`, so screens
 *   can show `error.message` and log `error.requestId`.
 */

const LOOPBACK_HOST = "127.0.0.1";

interface Connection {
  baseUrl: string;
  token: string;
}

let connection: Connection | null = null;

export function setConnection(port: number, token: string): void {
  connection = { baseUrl: `http://${LOOPBACK_HOST}:${port}`, token };
}

export function clearConnection(): void {
  connection = null;
}

/** Shape of every error body from the backend (backend/app/core/errors.py). */
interface ErrorBody {
  error?: {
    code?: string;
    message?: string;
    request_id?: string | null;
    details?: unknown;
  };
}

export class ApiError extends Error {
  constructor(
    /** HTTP status, or 0 when the request never reached the backend. */
    readonly status: number,
    readonly code: string,
    message: string,
    readonly requestId: string | null = null,
    readonly details: unknown = undefined,
  ) {
    super(message);
    this.name = "ApiError";
  }
}

type HttpMethod = "GET" | "POST" | "PUT" | "PATCH" | "DELETE";

interface RequestOptions {
  method?: HttpMethod;
  /** Sent as JSON. */
  body?: unknown;
  signal?: AbortSignal;
}

function parseJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  if (!connection) {
    throw new ApiError(0, "backend_unavailable", "The PrintFlow backend is not connected.");
  }

  const headers: Record<string, string> = { Authorization: `Bearer ${connection.token}` };
  let body: string | undefined;
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.body);
  }

  let response: Response;
  try {
    response = await fetch(`${connection.baseUrl}${path}`, {
      method: options.method ?? "GET",
      headers,
      body,
      signal: options.signal,
      cache: "no-store",
    });
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") {
      throw cause;
    }
    throw new ApiError(0, "network_error", "Could not reach the PrintFlow backend.");
  }

  const text = await response.text();
  const data = text ? parseJson(text) : null;

  if (!response.ok) {
    const error = (data as ErrorBody | null)?.error;
    throw new ApiError(
      response.status,
      error?.code ?? "http_error",
      error?.message ?? `Request failed with status ${response.status}.`,
      error?.request_id ?? response.headers.get("X-Request-ID"),
      error?.details,
    );
  }

  return data as T;
}
