/**
 * Portal P3: preparing an Office file by hand. Shared by the Documents panel
 * and the order's Files step (R1).
 *
 * - "Open in Word": the backend makes (once) a working copy, and the desktop
 *   app opens it. The customer's original never changes.
 * - "Attach edited PDF": the PDF staff saved becomes the file's print file;
 *   its pages are counted and a portal file's line is priced.
 */
import { invoke } from "@tauri-apps/api/core";

import { attachPreparedPdf, makeWorkingCopy, MAX_FILE_BYTES, officeProgram, type DocumentRecord } from "../../../api/documents";

export type OfficeResult = { ok: true; message: string } | { ok: false; message: string };

/** API errors are thrown; the desktop app's own refusal comes back as { ok: false }. */
export async function openInOffice(document: DocumentRecord): Promise<OfficeResult> {
  const program = officeProgram(document) ?? "its program";
  const copy = await makeWorkingCopy(document.id);
  try {
    await invoke("open_working_copy", { documentId: copy.document_id, fileName: copy.file_name });
  } catch (caught) {
    // The desktop app's own short message (never a file name or path).
    return { ok: false, message: typeof caught === "string" ? caught : "The file could not be opened." };
  }
  return {
    ok: true,
    message: copy.new_copy
      ? `Opened a copy of ${document.name} in ${program}. Edit it, then choose File, Save As, PDF, and attach that PDF here.`
      : `Opened your working copy of ${document.name} again; your earlier edits are kept.`,
  };
}

export async function attachEditedPdf(document: DocumentRecord, file: File): Promise<OfficeResult> {
  if (file.size > MAX_FILE_BYTES) {
    return { ok: false, message: `${file.name}: larger than ${MAX_FILE_BYTES / (1024 * 1024)} MB.` };
  }
  const result = await attachPreparedPdf(document.id, file);
  return { ok: true, message: `${document.name}: ${result.message}` };
}
