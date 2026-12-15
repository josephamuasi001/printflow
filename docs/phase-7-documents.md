# PrintFlow – Phase 7: Documents and the customer upload portal

Phase 7 lets staff attach customers' files to orders, checks every file
safely, and (in later milestones) prepares files for printing and adds a
customer upload portal on the shop's Wi-Fi.

| Milestone | Content | Commit |
|---|---|---|
| M1 | Document core (backend): migration `0007`, storage, streaming upload, content checks in a separate process, integrity check, permissions, audit, dependency clean-up | (this commit) |
| M2 | Preparation: background queue, images and text to PDF, previews, migration `0008` | (this commit) |
| M3 | Portal backend | – |
| M4 | Customer portal pages | – |
| M5 | Staff screens and this document's final version | – |

**Nothing is ever printed automatically.** Printing is Phase 8 and only ever
by staff action.

## 1. Rules (M1)

| Topic | Rule |
|---|---|
| Accepted files | PDF, JPG/JPEG, PNG, DOC, DOCX, XLS, XLSX, PPT, PPTX, RTF, TXT. Anything else is refused ("save it as PDF"). |
| Size | At most 100 MB per file (owner's decision). |
| Type | Decided from the file's **content**. The name's extension must agree; the browser's file type is ignored. |
| Dangerous content | Refused: macros (any format), ActiveX controls, links to outside content other than web hyperlinks (for example remote templates), RTF embedded objects and remote templates, Excel 4.0 macro sheets. |
| Protected files | Password-protected PDFs and Office files are refused (they could not be printed anyway). |
| Originals | Kept exactly as received, read-only, and never overwritten. Converted files will get their own folder (M2). |
| Which order | Every staff upload belongs to an order. Uploading and removing work on **open** orders only (received, in progress, ready for pickup). |
| Who sees | Whoever can see the order. Operators see open orders only. |
| Removal | Needs a reason (3–500 characters) and is final. The file stays on disk until the owner decides how long files are kept. |
| Office files | Accepted and kept, marked **"Staff must prepare"**. There is no converter: no LibreOffice, and no Microsoft Office automation in M1 (owner's decision). |

### Status of a document

| Status | Meaning | Types |
|---|---|---|
| `ready` | Can be used as it is | PDF |
| `pending_conversion` | PrintFlow will make the PDF itself (M2) | JPG, PNG, TXT |
| `needs_preparation` | Staff prepare the PDF | DOC, DOCX, XLS, XLSX, PPT, PPTX, RTF |
| `conversion_failed` | Automatic preparation failed; staff can retry | JPG, PNG, TXT |

## 2. Where files are stored

```
%LOCALAPPDATA%\com.printflow.app\documents\
    originals\ab\<document id>   the uploaded bytes, read-only
    incoming\<random>.part       uploads still arriving or being checked
```

- File names on disk are random ids only. The name a file had when it was
  uploaded (which often contains a customer's name) is kept **only in the
  database**. It is never written to logs, to the audit log or into a path.
- `ab` is the last two hex digits of the id, which spreads files over 256
  folders.
- `incoming` is emptied every time the backend starts. Its contents are
  uploads interrupted by a crash or power cut.
- An original is moved into place with a single rename, so it is complete
  or absent, never half-written. It is then marked read-only.
- Uploads are refused when less than **1 GiB** would be left free on the
  disk. This protects the database and its backups. It is a technical
  margin; the portal's own disk floor is still an open decision.

## 3. Upload protocol

`POST /api/v1/documents?order_id=<id>`. The request body is the file's raw
bytes (not a form, so no extra library is needed). It carries two headers:

```
Content-Length: <exact size>          required (no chunked uploads)
X-File-Name: <percent-encoded name>   e.g. encodeURIComponent(file.name)
```

1. **Before any bytes are kept**, the backend checks:
   - the sign-in and permission;
   - that the order exists, can be seen and is open;
   - the name (cleaned: path parts, control characters and the
     right-to-left override trick are removed);
   - the extension;
   - the size (0 bytes → 422, over 100 MB → 413);
   - the free disk space.
2. **While receiving**, it streams the body to `incoming`, computes the
   SHA-256 fingerprint and stops as soon as more bytes arrive than announced.
3. **Checking:** the file is checked in a separate process (section 4).
4. **Result:**
   - *Accepted:* the file is moved into `originals` and the document is
     recorded and audited in one transaction. If recording fails, for
     example because the order was cancelled in the meantime, the stored
     file is deleted again.
   - *Refused:* the bytes are deleted and the refusal is audited (type,
     size, fingerprint and reason; never the name).

## 4. The content checks

Every check runs in a **separate, short-lived process**
(`backend/app/services/documents/checker.py`, started by `isolation.py`),
with a 60-second limit and at most two at a time. A file built to crash or
hang a parser only ends that process; the backend then refuses the file.

How the process is started:

- It is a plain `subprocess` with explicit null standard handles. Python's
  `multiprocessing` hung on Windows because its children inherit the stdin
  pipe that Tauri holds open. That was found by the real-process test.
- It starts the real interpreter directly, so a timeout kill stops it
  completely.
- It runs with no console window and at below-normal priority.
- Its answer is a small JSON message that is size-limited and
  shape-checked. Its other output goes to the null device.

| Type | What is checked |
|---|---|
| PDF | Opens with PyMuPDF. Refused if password-protected, damaged or without pages. Records the page count and page sizes in mm. |
| JPG, PNG | The size is read from the header first. Refused above 100 million pixels or 30,000 px on a side, before decoding (this stops "decompression bombs"). The whole image is then decoded to prove it is complete. JPEGs must end properly, because MuPDF quietly fills in truncated ones. |
| DOCX, XLSX, PPTX | A ZIP checked with Python's `zipfile`: at most 10,000 parts, at most 1 GiB unpacked, and a compression ratio of at most 200:1 for parts over 1 MiB (this stops ZIP bombs). Encrypted entries are refused, and every part's checksum is verified. The content types must say Word, Excel or PowerPoint, matching the name. Macros, macro-enabled content types, embedded macro files, ActiveX controls and external links other than hyperlinks are refused. XML with DTD or entity definitions is refused. |
| DOC, XLS, PPT | The compound-file directory is read by our own small reader (`ole2.py`, standard library only). The main stream must match the name. Refused: macro storages, encrypted files (Word's encryption flag, Excel's `FILEPASS`, encrypted packages), and Excel 4.0 macro or VBA sheets. Broken or looping sector chains count as damaged. |
| RTF | Refused if it has embedded objects (`\object`, `\objdata` …), a remote template, or is incomplete. |
| TXT | Must be UTF-8, UTF-16 with a byte-order mark, or Windows-1252, with no binary control characters and not empty. |

## 5. Database (migration `0007`)

There is one new table, `documents`. No existing table is changed or rebuilt,
and no data is copied or invented. A verified backup is taken before the
migration, as for every migration.

| Column | Meaning |
|---|---|
| `order_id` | The order (required for staff uploads) |
| `source` | `staff`, or `portal` (M3) |
| `original_name` | The name at upload. Shown to staff only. |
| `detected_type`, `size_bytes`, `sha256` | What the content is, its exact size and its fingerprint |
| `storage_key` | `originals/ab/<id>`. Only this exact form is ever turned into a path. |
| `status`, `page_count`, `analysis` | The status (section 1), the page count when known, and JSON facts (page sizes, pixels, text encoding) |
| `uploaded_by_employee_id`, `created_at` | Who uploaded it and when |
| `removed_at`, `removed_by_employee_id`, `removal_reason` | Removal: all set together, or none |

- **CHECK constraints** cover the type, status and source lists; the size
  range; the fingerprint format; the name length; the page count; that
  `analysis` is valid JSON; and that the removal fields go together.
- **Triggers:**
  - `trg_documents_no_delete`: documents are never deleted.
  - `trg_documents_facts_fixed`: the type, size, fingerprint, name, storage
    place, uploader and creation time never change. An order can be set
    once (for portal documents, M3). A removal is final.
- Both triggers are in the start-up protected-trigger check. As with the
  other protected tables, triggers are not absolute protection against
  someone with direct access to the database file.
- The downgrade (a developer tool only) refuses while documents exist.

## 6. API

| Route | Permission | What it does |
|---|---|---|
| `GET /documents?order_id=…&include_removed=false` | `documents.view` | The order's documents |
| `POST /documents?order_id=…` | `documents.manage` | Upload (section 3) |
| `GET /documents/{id}` | `documents.view` | One document |
| `GET /documents/{id}/file` | `documents.view` | Downloads the original. It is verified first, sent as an attachment with `nosniff` and `no-store`, and audited. |
| `POST /documents/{id}/verify` | `documents.view` | Integrity check: `ok`, `changed` or `missing`. Audited. |
| `POST /documents/{id}/remove` | `documents.manage` | Remove, with `{"reason": "…"}` |

Error codes:

- `invalid_file_name`, `unsupported_type`, `empty_file`
- `file_too_large` (413), `length_required` (411)
- `size_mismatch`, `upload_interrupted`
- `type_mismatch`, `macros_not_allowed`, `dangerous_content`,
  `encrypted_file`, `zip_bomb`, `image_too_large`, `damaged_file`,
  `no_pages`, `not_text`, `analysis_timeout`, `analysis_failed`
- `disk_full` (507), `order_closed`, `document_removed`,
  `file_integrity_failed`, `reason_required`

CORS now also allows the `X-File-Name` request header. Nothing else in the
security setup changed: the API is still on 127.0.0.1 with the per-launch
token.

## 7. Permissions and audit

| Permission | Owner/Admin | Cashier | Operator |
|---|:-:|:-:|:-:|
| `documents.view` *(new)* | ✔ | ✔ | ✔ |
| `documents.manage` | ✔ | | ✔ |

Whether cashiers may upload at the counter is still an **open owner's
decision**. Until then they can view and download, but not upload or remove.

Audit actions:

- `document.uploaded`
- `document.upload_refused`
- `document.downloaded`
- `document.integrity_checked` (outcome `failure` when a file is changed
  or missing)
- `document.removed`

Details hold ids, the type, status, size, fingerprint, page count and
reason, never the file's name. Refused permission checks are audited as
before (`auth.permission_denied`).

## 8. Dependencies

PyMuPDF 2.2 (AGPL-3.0) stays: it is used for PDFs and images. Its unused
extras were removed:

- `pymupdf4llm`, `pymupdf_layout`, `onnxruntime`, `numpy`, `networkx`
- `flatbuffers` and `protobuf` (used only by `onnxruntime`)

The project's virtual environment went from **338 MB to 208 MB**. No new
package was added.

PyMuPDF's package metadata still lists those extras as requirements,
although its core never loads them (a test proves this). So:

```powershell
pip install --no-deps -r requirements.txt
```

`requirements.txt` pins every package, including indirect ones. `pip check`
now reports PyMuPDF's five unused requirements as missing; that is expected.

## 9. Preparation (M2)

- **Queue:** one background thread, one document at a time, oldest first.
  It starts with the backend and is woken by each upload. Waiting work is
  picked up again after a restart.
- **Per document:**
  1. The original is verified first; a changed original is never converted.
  2. Conversion runs in the separate checking process (`checker.py
     --prepare`), with a **180-second** limit, in a private `work\` folder.
     That folder is emptied at start-up.
  3. The results are moved into place, and the row is updated and audited.
- **Output:**
  - JPG/PNG become one A4 page, oriented to match the image, scaled to fit
    10 mm margins. JPEG data is embedded unchanged.
  - TXT becomes Courier 10 pt on A4 with 15 mm margins. Long lines wrap and
    a form feed starts a new page.
  - PDFs are used as they are. Their print file is the original.
  - These layouts are technical defaults. The paper actually used is chosen
    when printing (Phase 8).
- **Storage:** prepared PDFs are kept in `prepared\ab\<id>.pdf`, read-only
  and separate from originals, with their own SHA-256 and size. PNG previews
  of the first **20** pages (long side 1000 px) are kept in
  `previews\ab\<id>\<n>.png`.
- **Migration `0008`:**
  - adds `prepared_key`, `prepared_sha256`, `prepared_size_bytes`,
    `prepared_at`, `preview_pages` and `preparation_error` (`ADD COLUMN`
    only);
  - replaces `trg_documents_facts_fixed` with a version under which a
    recorded prepared PDF can never be swapped.
- **API:**
  - `GET /documents/{id}/prepared` (`documents.view`): the print file,
    verified and audited;
  - `GET /documents/{id}/previews/{n}` (`documents.view`): a PNG, served
    only after the file it shows is verified;
  - `POST /documents/{id}/prepare` (`documents.manage`): retry a failed
    preparation.
  - New error code: `not_prepared`.
- **Audit:** `document.prepared`, `document.preparation_failed`,
  `document.preparation_retried`, and `document.downloaded` with
  `{"file": "prepared"}`.
- **Failures** are recorded once (status `conversion_failed` and an error
  code). They are never retried in a loop. For a PDF, a preview failure
  leaves it `ready`.

## 10. Known limitations and open decisions

- **Open decisions:**
  - **Retention:** how long originals are kept. Removal keeps the file.
  - **Cashier uploads:** whether cashiers get `documents.manage`.
  - The portal decisions (network, reference format, tracking page and
    others) are needed before M3.
- **PowerPoint 97-2003 macros** are stored inside the main stream and are
  not detected; PowerPoint does not run macros automatically when a file
  opens. **DDE fields** in Word files are not scanned; Office has disabled
  them by default since 2018. Both are reasons to open customer files with
  care.
- A file left in `originals` without a database row is possible only if
  the computer stops between the rename and the commit. It is harmless and
  can be found by a later clean-up.
- Text files are set in the built-in Courier font, which covers Latin
  characters only; other scripts print as "?".
- Office and RTF files get no previews (there is no converter).
- On shutdown a running conversion is abandoned and done again at the next
  start.
- The checking process has a time limit but no memory limit. Images are
  capped by size before decoding.
- The packaged app (Phase 11) starts the checker as
  `printflow-backend.exe --check-file …`. A PyInstaller one-file build
  starts a second process, so the kill-on-timeout behaviour must be
  rechecked then.
