/**
 * Calls to /api/v1/documents (backend/app/api/v1/documents.py), Phase 7.
 *
 * Viewing and downloading need `documents.view` (and the order must be
 * visible to this employee); uploading, removing and retrying preparation
 * need `documents.manage`. The backend checks every file's content and
 * fingerprint; this screen only sends and shows.
 *
 * File names may contain customers' names: never logged or stored.
 */

import { apiFile, apiRequest, apiUpload } from "./client";

export type DocumentStatus = "ready" | "pending_conversion" | "needs_preparation" | "conversion_failed";

export interface EmployeeRef {
  id: string;
  full_name: string | null;
}

export interface DocumentRecord {
  id: string;
  order_id: string | null;
  name: string;
  type: string;
  type_label: string;
  status: DocumentStatus;
  status_label: string;
  size_bytes: number;
  sha256: string;
  page_count: number | null;
  uploaded_by: EmployeeRef | null;
  uploaded_at: string;
  removed: boolean;
  removed_at: string | null;
  removed_by: EmployeeRef | null;
  removal_reason: string | null;
  prepared_at: string | null;
  prepared_size_bytes: number | null;
  preview_pages: number;
  preparation_error: string | null;
}

export interface VerifyResult {
  document_id: string;
  ok: boolean;
  result: "ok" | "missing" | "changed";
}

export interface PrintAttempt {
  id: string;
  document_id: string;
  order_id: string;
  employee: EmployeeRef;
  outcome: "pending" | "submitted" | "printed" | "cancelled" | "failed";
  printer_name: string | null;
  submitted_at: string | null;
  confirmed_at: string | null;
  reason: string | null;
  created_at: string;
}

export interface PrintQueueItem {
  document: DocumentRecord;
  order_number: string;
  order_status: string;
  order_status_label: string;
  attempts: PrintAttempt[];
}

/** Same limits as backend/app/models/document.py. */
export const MAX_FILE_BYTES = 100 * 1024 * 1024;
export const REASON_MAX_LENGTH = 500;
export const ACCEPTED_EXTENSIONS = ".pdf,.jpg,.jpeg,.png,.doc,.docx,.xls,.xlsx,.ppt,.pptx,.rtf,.txt";

const BASE = "/api/v1/documents";
const id = encodeURIComponent;

export async function listDocuments(orderId: string, includeRemoved = false): Promise<DocumentRecord[]> {
  const params = new URLSearchParams({ order_id: orderId });
  if (includeRemoved) params.set("include_removed", "true");
  const result = await apiRequest<{ documents: DocumentRecord[] }>(`${BASE}?${params.toString()}`);
  return result.documents;
}

export function getDocument(documentId: string): Promise<DocumentRecord> {
  return apiRequest(`${BASE}/${id(documentId)}`);
}

export function uploadDocument(orderId: string, file: File): Promise<DocumentRecord> {
  return apiUpload(`${BASE}?order_id=${id(orderId)}`, file, { "X-File-Name": encodeURIComponent(file.name) });
}

export function downloadOriginal(documentId: string): Promise<Blob> {
  return apiFile(`${BASE}/${id(documentId)}/file`);
}

/** The separately stored, fingerprint-verified prepared PDF. */
export function downloadPrintFile(documentId: string): Promise<Blob> {
  return apiFile(`${BASE}/${id(documentId)}/prepared`);
}

export function getPreview(documentId: string, page: number): Promise<Blob> {
  return apiFile(`${BASE}/${id(documentId)}/previews/${page}`);
}

export function verifyDocument(documentId: string): Promise<VerifyResult> {
  return apiRequest(`${BASE}/${id(documentId)}/verify`, { method: "POST" });
}

export function removeDocument(documentId: string, reason: string): Promise<DocumentRecord> {
  return apiRequest(`${BASE}/${id(documentId)}/remove`, { method: "POST", body: { reason } });
}

export function retryPreparation(documentId: string): Promise<DocumentRecord> {
  return apiRequest(`${BASE}/${id(documentId)}/prepare`, { method: "POST" });
}

const PRINT_JOBS = "/api/v1/print-jobs";

export async function listPrintQueue(): Promise<PrintQueueItem[]> {
  const result = await apiRequest<{ documents: PrintQueueItem[] }>(PRINT_JOBS);
  return result.documents;
}

export function createPrintAttempt(documentId: string): Promise<PrintAttempt> {
  return apiRequest(PRINT_JOBS, { method: "POST", body: { document_id: documentId } });
}

export function downloadAttemptFile(attemptId: string): Promise<Blob> {
  return apiFile(`${PRINT_JOBS}/${id(attemptId)}/file`);
}

export function reportPrintSubmission(
  attemptId: string,
  printerName: string | null,
  manuallyConfirmed: boolean,
): Promise<PrintAttempt> {
  return apiRequest(`${PRINT_JOBS}/${id(attemptId)}/submitted`, {
    method: "POST",
    body: { printer_name: printerName, manually_confirmed: manuallyConfirmed },
  });
}

export function confirmPrintOutcome(
  attemptId: string,
  outcome: "printed" | "cancelled" | "failed",
  reason?: string,
): Promise<PrintAttempt> {
  return apiRequest(`${PRINT_JOBS}/${id(attemptId)}/confirm`, {
    method: "POST",
    body: { outcome, reason },
  });
}

/** A print file exists only after a separately fingerprinted prepared PDF was recorded. */
export function hasPrintFile(document: DocumentRecord): boolean {
  return document.prepared_at !== null && document.status === "ready";
}

/** Preparation still running or waiting in the queue. */
export function isPreparing(document: DocumentRecord): boolean {
  if (document.removed) return false;
  if (document.status === "pending_conversion") return true;
  return document.status === "ready" && document.preparation_error === null && document.prepared_at === null;
}
