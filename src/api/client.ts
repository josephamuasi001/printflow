/**
 * The single place where the frontend talks to the FastAPI backend.
 *
 * - Adds the per-launch API token to every request automatically.
 * - Keeps the token in memory only (never localStorage/sessionStorage), so it
 *   disappears when the window closes.
 * - Turns the backend's standard error format into an `ApiError`, so screens
 *   can show `error.message` and log `error.requestId`.
 * - Adds the employee's session token (X-PrintFlow-Session) once someone has
 *   signed in. It is also kept in memory only: closing or reloading the window
 *   signs the person out.
 * - Reports two situations to the app, wherever they happen: the session has
 *   ended (401 `session_invalid`) and a password change is required (403
 *   `password_change_required`). The backend decides both; React only reacts.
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

// --- Employee session -----------------------------------------------------

const SESSION_HEADER = "X-PrintFlow-Session";

let sessionToken: string | null = null;

export function setSessionToken(token: string | null): void {
  sessionToken = token;
}

export function hasSessionToken(): boolean {
  return sessionToken !== null;
}

export type SessionProblem = "session_invalid" | "password_change_required";
type SessionListener = (problem: SessionProblem) => void;
const sessionListeners = new Set<SessionListener>();

/** Be told when any request finds the session ended or a password change pending. */
export function onSessionProblem(listener: SessionListener): () => void {
  sessionListeners.add(listener);
  return () => sessionListeners.delete(listener);
}

function reportSessionProblem(problem: SessionProblem): void {
  for (const listener of sessionListeners) listener(problem);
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

/**
 * Send one request with the API token and session; throw an ApiError for any
 * failed response (after reporting session problems). Returns the response
 * with its body still unread.
 */
async function send(
  path: string,
  method: HttpMethod,
  extraHeaders: Record<string, string>,
  body: BodyInit | undefined,
  signal: AbortSignal | undefined,
): Promise<Response> {
  if (!connection) {
    throw new ApiError(0, "backend_unavailable", "The PrintFlow backend is not connected.");
  }

  const headers: Record<string, string> = { Authorization: `Bearer ${connection.token}`, ...extraHeaders };
  const sentSession = sessionToken;
  if (sentSession !== null) {
    headers[SESSION_HEADER] = sentSession;
  }

  let response: Response;
  try {
    response = await fetch(`${connection.baseUrl}${path}`, { method, headers, body, signal, cache: "no-store" });
  } catch (cause) {
    if (cause instanceof DOMException && cause.name === "AbortError") {
      throw cause;
    }
    throw new ApiError(0, "network_error", "Could not reach the PrintFlow backend.");
  }
  if (response.ok) return response;

  const text = await response.text();
  const data = text ? parseJson(text) : null;
  const error = (data as ErrorBody | null)?.error;
  const code = error?.code ?? "http_error";
  // Only react if this request used the CURRENT session: an old request
  // finishing after a new sign-in must not sign the new session out.
  if (sentSession !== null && sentSession === sessionToken) {
    if (response.status === 401 && code === "session_invalid") {
      sessionToken = null;
      reportSessionProblem("session_invalid");
    } else if (response.status === 403 && code === "password_change_required") {
      reportSessionProblem("password_change_required");
    }
  }
  throw new ApiError(
    response.status,
    code,
    error?.message ?? `Request failed with status ${response.status}.`,
    error?.request_id ?? response.headers.get("X-Request-ID"),
    error?.details,
  );
}

export async function apiRequest<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const headers: Record<string, string> = {};
  let body: string | undefined;
  if (options.body !== undefined) {
    headers["Content-Type"] = "application/json";
    body = JSON.stringify(options.body);
  }
  const response = await send(path, options.method ?? "GET", headers, body, options.signal);
  const text = await response.text();
  return (text ? parseJson(text) : null) as T;
}

/**
 * Upload a file as the raw request body (Phase 7 documents and the portal).
 * `headers` adds e.g. X-File-Name; the browser sets Content-Length itself.
 */
export async function apiUpload<T>(
  path: string,
  file: Blob,
  headers: Record<string, string>,
  method: "POST" | "PUT" = "POST",
): Promise<T> {
  const response = await send(path, method, { "Content-Type": "application/octet-stream", ...headers }, file, undefined);
  const text = await response.text();
  return (text ? parseJson(text) : null) as T;
}

/** Fetch a file (a document, a preview, the QR code) as a Blob, kept in memory only. */
export async function apiFile(path: string, signal?: AbortSignal): Promise<Blob> {
  const response = await send(path, "GET", {}, undefined, signal);
  return response.blob();
}
