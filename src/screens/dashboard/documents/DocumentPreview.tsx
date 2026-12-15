import { ChevronLeft, ChevronRight, X } from "lucide-react";
import { useEffect, useState } from "react";

import { getPreview } from "../../../api/documents";
import { FormError, type ErrorView } from "../../../components/Form";
import { dataUrl } from "../../../utils/files";

interface Props {
  documentId: string;
  name: string;
  /** How many page previews exist (the first pages, at most 20). */
  pages: number;
  /** The document's full page count, when known. */
  pageCount: number | null;
  explain: (error: unknown) => ErrorView;
  onClose: () => void;
}

/**
 * Page previews made by PrintFlow (Phase 7 M2). Each PNG is fetched with the
 * session and shown as a data: URL (the app's CSP allows no other image
 * sources). Nothing is kept after the viewer closes.
 */
export function DocumentPreview({ documentId, name, pages, pageCount, explain, onClose }: Props) {
  const [page, setPage] = useState(1);
  const [image, setImage] = useState<string | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);

  useEffect(() => {
    let current = true;
    setImage(null);
    setError(null);
    getPreview(documentId, page)
      .then(dataUrl)
      .then(
        (url) => {
          if (current) setImage(url);
        },
        (caught: unknown) => {
          if (current) setError(explain(caught));
        },
      );
    return () => {
      current = false;
    };
  }, [documentId, page, explain]);

  return (
    <section className="panel preview" aria-label={`Preview of ${name}`}>
      <div className="preview__bar">
        <h3 className="preview__title">{name}</h3>
        <button type="button" className="button button--secondary button--small button--icon" onClick={onClose}>
          <X aria-hidden="true" size={14} />
          Close preview
        </button>
      </div>
      <div className="button-row button-row--tight preview__nav">
        <button
          type="button"
          className="button button--secondary button--small button--icon"
          disabled={page <= 1}
          onClick={() => setPage((value) => value - 1)}
        >
          <ChevronLeft aria-hidden="true" size={14} />
          Previous
        </button>
        <span className="muted">
          Page {page} of {pages}
          {pageCount !== null && pageCount > pages ? ` (previews show the first ${pages} of ${pageCount} pages)` : ""}
        </span>
        <button
          type="button"
          className="button button--secondary button--small button--icon"
          disabled={page >= pages}
          onClick={() => setPage((value) => value + 1)}
        >
          Next
          <ChevronRight aria-hidden="true" size={14} />
        </button>
      </div>
      <FormError error={error} />
      {image === null && !error && <p className="muted">Loading page {page}…</p>}
      {image !== null && <img className="preview__image" src={image} alt={`Page ${page} of ${name}`} />}
    </section>
  );
}
