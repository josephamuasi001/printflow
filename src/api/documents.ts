/**
 * Calls to /api/v1/documents (backend/app/api/v1/documents.py), Phase 7.
 *
 * Viewing and downloading need `documents.view` (and the order must be
 * visible to this employee); uploading, removing and retrying preparation
 * need `documents.manage`. The backend checks every file's content and
 * fingerprint; this screen only sends and shows.
 *
 * File names may contain customers' names: never logged or stored.
 *
 * Phase 12 M5: every new staff upload names the order line it is printed
 * for, and a print attempt needs staff's confirmation of that line's
 * printer settings. No prices are ever part of these settings.
 *
 * Portal P3: an Office file is opened as a working copy (the original
 * never changes), saved as PDF by staff and attached as its print-ready PDF.
 */

import { apiFile, apiRequest, apiUpload } from "./client";

export type DocumentStatus = "ready" | "pending_conversion" | "needs_preparation" | "conversion_failed";

export interface EmployeeRef {
  id: string;
  full_name: string | null;
}

export type ColourChoice = "black_white" | "colour";
export type SidesChoice = "single" | "double";
export type SettingName = "paper" | "colour" | "sides" | "copies";

export interface LineRef {
  id: string;
  line_no: number;
  description: string;
  removed: boolean;
}

/** null: the request does not say; staff choose it. */
export interface PrintSettings {
  paper: string | null;
  colour: ColourChoice | null;
  sides: SidesChoice | null;
  copies: number;
  /** Manual jobs such as lamination; never printer settings. */
  extras: string[];
  /** K4 some pages in colour: "1, 3, 7–9", and the pages per copy. */
  colour_pages?: string | null;
  page_count?: number | null;
  /** O1: how the pages sit on the sheet; null = Automatic (as the file is). */
  orientation?: Orientation | null;
}

export type Orientation = "portrait" | "landscape";

export const ORIENTATION_LABELS: Record<Orientation, string> = { portrait: "Portrait", landscape: "Landscape" };

export type PrintPartKey = "colour" | "black_white";

/** K4: one of the two jobs of a file with some pages in colour (each printed separately). */
export interface PrintPart {
  key: PrintPartKey;
  label: string;
  colour: ColourChoice;
  /** For the printer, e.g. "1,3,7-9". */
  pages: string;
  pages_label: string;
  page_total: number;
  /** Colour job, double-sided: black-and-white backs of colour pages, drawn in greys. */
  grey_pages: string | null;
  grey_pages_label: string | null;
}

export interface RequestedSettings {
  /** pages_mismatch: the file's pages differ from the line's, so its colour pages cannot be printed. */
  state: "ready" | "line_required" | "line_removed" | "pages_mismatch";
  source: "order_line" | "portal_request" | null;
  line: LineRef | null;
  settings: PrintSettings | null;
  missing: SettingName[];
  /** K4: empty for ordinary files. */
  parts?: PrintPart[];
  /** T2 (print settings only): jobs already sent to a printer: "file", or a part key. Printing one again is a reprint. */
  already_sent?: string[];
}

export interface ConfirmedSettings {
  paper: string;
  colour: ColourChoice;
  sides: SidesChoice;
  copies: number;
  chosen_by_staff: SettingName[];
  /** K4: which job of a file with some pages in colour. */
  part?: PrintPartKey | null;
}

export interface SavedSettings extends ConfirmedSettings {
  source: "order_line" | "portal_request" | null;
  line_no: number | null;
  extras: string[];
  pages?: string | null;
  grey_pages?: string | null;
  orientation?: Orientation | null;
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
  order_line_id: string | null;
  print_settings: RequestedSettings | null;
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
  /** What staff confirmed before printing; null for attempts made before Phase 12 M5. */
  settings: SavedSettings | null;
  settings_confirmed_at: string | null;
  /** T2: "order" the first time this file (or part) was sent to a printer, "reprint" after; null before sending or before 0.7.0. */
  print_kind?: "order" | "reprint" | null;
  reprint_reason?: string | null;
  pages?: number | null;
  copies?: number | null;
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
export const PAPER_MAX_LENGTH = 60;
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

export function uploadDocument(orderId: string, lineId: string, file: File): Promise<DocumentRecord> {
  const params = new URLSearchParams({ order_id: orderId, order_line_id: lineId });
  return apiUpload(`${BASE}?${params.toString()}`, file, { "X-File-Name": encodeURIComponent(file.name) });
}

/** Link a file to (another) active line of its own order. */
export function linkDocumentLine(documentId: string, lineId: string): Promise<DocumentRecord> {
  return apiRequest(`${BASE}/${id(documentId)}/line`, { method: "POST", body: { order_line_id: lineId } });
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

// --- Portal P3: Office files prepared by staff ---------------------------------------------------

/** Word, Excel, PowerPoint and RTF: converted with the installed Office (R2); by hand if that fails. */
const OFFICE_PROGRAMS: Record<string, string> = {
  doc: "Word",
  docx: "Word",
  rtf: "Word",
  xls: "Excel",
  xlsx: "Excel",
  ppt: "PowerPoint",
  pptx: "PowerPoint",
};

/** "Word", "Excel" or "PowerPoint" for an Office or RTF file; null otherwise. */
export function officeProgram(document: DocumentRecord): string | null {
  return OFFICE_PROGRAMS[document.type] ?? null;
}

/** R2: PrintFlow converts Office files with the installed Office; this one
 * is still waiting or being converted (nothing for staff to do yet). */
export function isConvertingOffice(document: DocumentRecord): boolean {
  return (
    officeProgram(document) !== null &&
    !document.removed &&
    document.prepared_at === null &&
    document.status === "needs_preparation" &&
    document.preparation_error === null
  );
}

/** Automatic conversion did not work: staff prepare it by hand (Open in
 * Word, Attach edited PDF). */
export function needsOfficePreparation(document: DocumentRecord): boolean {
  return (
    officeProgram(document) !== null &&
    !document.removed &&
    document.prepared_at === null &&
    (document.status === "needs_preparation" || document.status === "conversion_failed") &&
    document.preparation_error !== null
  );
}

const OFFICE_FAILURES: Record<string, string> = {
  office_not_installed: "Microsoft Office is not installed on this PC, so PrintFlow could not convert it.",
  office_open_failed: "Office could not open it (it may be password-protected or damaged).",
  office_export_failed: "Office opened it but could not save it as a PDF (it may be empty).",
  office_timeout: "Office took too long to convert it.",
  office_no_output: "Office did not produce a PDF.",
  office_pdf_unreadable: "The PDF Office made could not be read.",
};

/** Why automatic conversion did not work, in plain words. */
export function officeFailure(document: DocumentRecord): string | null {
  if (!document.preparation_error) return null;
  return OFFICE_FAILURES[document.preparation_error] ?? "PrintFlow could not convert it.";
}

export interface WorkingCopy {
  document_id: string;
  /** e.g. PF-2026-FAYA-000123-line2.docx (never the customer's file name). */
  file_name: string;
  /** false: the copy made earlier, with any edits, is kept. */
  new_copy: boolean;
}

export type AttachPricing = "priced" | "already_priced" | "no_choices" | "not_permitted" | "not_priced";

export interface PreparedPdfResult {
  document: DocumentRecord;
  pricing: AttachPricing;
  line_no: number | null;
  message: string;
}

/** Make (once) the editable copy; the desktop app then opens it (open_working_copy). */
export function makeWorkingCopy(documentId: string): Promise<WorkingCopy> {
  return apiRequest(`${BASE}/${id(documentId)}/working-copy`, { method: "POST" });
}

/** Attach the PDF staff saved from the working copy as the file's print-ready PDF. */
/** R2: price a converted portal file's line from the customer's choices. */
export function priceFromChoices(documentId: string): Promise<Omit<PreparedPdfResult, "document">> {
  return apiRequest(`${BASE}/${id(documentId)}/price-from-choices`, { method: "POST" });
}

export function attachPreparedPdf(documentId: string, file: File): Promise<PreparedPdfResult> {
  return apiUpload(`${BASE}/${id(documentId)}/prepared-pdf`, file, { "X-File-Name": encodeURIComponent(file.name) });
}

const PRINT_JOBS = "/api/v1/print-jobs";

export async function listPrintQueue(): Promise<PrintQueueItem[]> {
  const result = await apiRequest<{ documents: PrintQueueItem[] }>(PRINT_JOBS);
  return result.documents;
}

export function getPrintSettings(documentId: string): Promise<RequestedSettings> {
  return apiRequest(`${PRINT_JOBS}/settings/${id(documentId)}`);
}

/** Creates the attempt only with a confirmation that matches the file's line. */
/** T2: ``reprintReason`` is required when this file (or this part) was already printed. */
export function createPrintAttempt(documentId: string, confirmed: ConfirmedSettings, reprintReason: string | null = null): Promise<PrintAttempt> {
  const body = reprintReason === null ? { document_id: documentId, confirmed } : { document_id: documentId, confirmed, reprint_reason: reprintReason };
  return apiRequest(PRINT_JOBS, { method: "POST", body });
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
  if (document.status === "pending_conversion" || isConvertingOffice(document)) return true;
  return document.status === "ready" && document.preparation_error === null && document.prepared_at === null;
}

export const COLOUR_LABELS: Record<ColourChoice, string> = { black_white: "Black and white", colour: "Colour" };
export const SIDES_LABELS: Record<SidesChoice, string> = { single: "Single-sided", double: "Double-sided" };

const PART_LABELS: Record<PrintPartKey, string> = { colour: "Colour pages", black_white: "Black and white pages" };

/**
 * "A4 · Bond · Colour · Double-sided · 2 copies" (unknown settings left out).
 * K4: a file with some pages in colour says which ("Colour on pages 3, 7–9");
 * a print attempt of one of its parts names the part and its pages.
 * O1: Portrait or Landscape is named; Automatic is left out.
 */
export function describeSettings(
  settings: Pick<PrintSettings, "paper" | "colour" | "sides" | "copies"> & {
    colour_pages?: string | null;
    part?: PrintPartKey | null;
    pages?: string | null;
    orientation?: Orientation | null;
  },
): string {
  const colour = settings.part
    ? `${PART_LABELS[settings.part]}${settings.pages ? ` (pages ${settings.pages.split(",").join(", ")})` : ""}`
    : settings.colour_pages
      ? `Colour on pages ${settings.colour_pages}, the rest black and white`
      : settings.colour
        ? COLOUR_LABELS[settings.colour]
        : null;
  const parts = [
    settings.paper,
    colour,
    settings.sides ? SIDES_LABELS[settings.sides] : null,
    settings.orientation ? ORIENTATION_LABELS[settings.orientation] : null,
    `${settings.copies} ${settings.copies === 1 ? "copy" : "copies"}`,
  ];
  return parts.filter((part): part is string => Boolean(part)).join(" · ");
}

/** P7 "Done editing": the saved working copy becomes the line's new file. */
export function replaceWithEditedCopy(documentId: string): Promise<DocumentRecord> {
  return apiRequest(`${BASE}/${id(documentId)}/use-edited-copy`, { method: "POST" });
}

/** P7: does the file's page count still match its line's price? */
export interface PriceCheck {
  needed: boolean;
  line_no: number | null;
  pages_before: number | null;
  pages_after: number | null;
  subtotal_before_pesewas: number | null;
  subtotal_after_pesewas: number | null;
  /** The order has a payment: its prices cannot change. */
  locked: boolean;
  problem: string | null;
}

export function getPriceCheck(documentId: string): Promise<PriceCheck> {
  return apiRequest(`${BASE}/${id(documentId)}/price-check`);
}

/** P7 "Update price": reprice the file's line; the customer's tracking page shows it. */
export function updatePriceAfterEdit(documentId: string, version: number): Promise<{ order_id: string; version: number }> {
  return apiRequest(`${BASE}/${id(documentId)}/update-price`, { method: "POST", body: { version } });
}
