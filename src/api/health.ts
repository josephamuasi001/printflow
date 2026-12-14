import { apiRequest } from "./client";

/** Mirrors `HealthResponse` in backend/app/api/v1/health.py. */
export interface HealthResponse {
  status: "ok";
  version: string;
  environment: "development" | "production";
  /** The backend answers 503 (an ApiError) instead of reporting a bad value. */
  database: "ok";
}

export function getHealth(signal?: AbortSignal): Promise<HealthResponse> {
  return apiRequest<HealthResponse>("/api/v1/health", { signal });
}
