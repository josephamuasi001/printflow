import { ArrowLeft, Download, Eye, FileDown } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { downloadOriginal, downloadPrintFile } from "../../../api/documents";
import { COLOUR_MODE_OPTIONS, LIMITS, type ColourMode } from "../../../api/orders";
import {
  acceptRequest,
  getRequest,
  MESSAGE_MAX_LENGTH,
  rejectRequest,
  startReview,
  UNPRICED_LABELS,
  type AcceptLine,
  type CustomerMode,
  type PortalRequest,
  type RequestItem,
} from "../../../api/portal";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { formatBytes, pdfName, saveFile } from "../../../utils/files";
import { formatDateTime, plural } from "../../../utils/format";
import { DocumentPreview } from "../documents/DocumentPreview";
import { CustomerPicker, type CustomerChoice } from "../orders/CustomerPicker";

interface Props {
  requestId: string;
  explain: (error: unknown) => ErrorView;
  /** orders.manage: accepting creates an order. */
  canAccept: boolean;
  /** customers.manage: accepting may add a new customer. */
  canAddCustomers: boolean;
  /** documents.view: open the request's files. */
  canSeeDocuments: boolean;
  onOpenOrder: (orderId: string) => void;
  onBack: () => void;
}

const BADGES: Record<string, string> = {
  submitted: "badge badge--info",
  under_review: "badge badge--warn",
  accepted: "badge badge--ok",
  rejected: "badge badge--error",
};

export function RequestStatusBadge({ request }: { request: PortalRequest }) {
  return <span className={BADGES[request.status] ?? "badge"}>{request.status_label}</span>;
}

/** One customer request: details, files with previews, and the decision. */
export function RequestDetail({ requestId, explain, canAccept, canAddCustomers, canSeeDocuments, onOpenOrder, onBack }: Props) {
  const [request, setRequest] = useState<PortalRequest | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [mode, setMode] = useState<"none" | "accept" | "reject">("none");
  const [busy, setBusy] = useState(false);
  const [previewing, setPreviewing] = useState<RequestItem | null>(null);

  const load = useCallback(async () => {
    try {
      setRequest(await getRequest(requestId));
      setError(null);
    } catch (caught) {
      setError(explain(caught));
    }
  }, [requestId, explain]);

  useEffect(() => {
    void load();
  }, [load]);

  const back = (
    <button type="button" className="button button--secondary button--icon back-button" onClick={onBack}>
      <ArrowLeft aria-hidden="true" size={16} />
      All requests
    </button>
  );

  if (!request) {
    return (
      <>
        {back}
        <FormError error={error} />
        {!error && <p className="muted">Loading request…</p>}
      </>
    );
  }

  const pending = request.status === "submitted" || request.status === "under_review";

  async function review() {
    setBusy(true);
    try {
      setRequest(await startReview(requestId));
      setMessage("You are reviewing this request. The customer sees \"Being reviewed\".");
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  async function download(item: RequestItem, printFile: boolean) {
    if (!item.document_id) return;
    try {
      const blob = printFile ? await downloadPrintFile(item.document_id) : await downloadOriginal(item.document_id);
      saveFile(blob, printFile ? pdfName(item.name) : item.name);
    } catch (caught) {
      setError(explain(caught));
    }
  }

  return (
    <>
      {back}
      <section className="panel">
        <h2 className="order-number">{request.reference}</h2>
        <RequestStatusBadge request={request} />
        <dl className="details">
          <dt>Customer (as typed)</dt>
          <dd>{request.customer_name}</dd>
          <dt>Phone</dt>
          <dd>{request.phone}</dd>
          <dt>Sent</dt>
          <dd>{formatDateTime(request.submitted_at)}</dd>
          <dt>Estimate</dt>
          <dd>
            {request.estimate ?? "—"}
            {request.unpriced_items ? ` + ${plural(request.unpriced_items, "unpriced file")}` : ""}{" "}
            <span className="muted">(customer's estimate, not final)</span>
          </dd>
          {request.customer_note && (
            <>
              <dt>Message</dt>
              <dd className="preserve-lines">{request.customer_note}</dd>
            </>
          )}
          {request.reviewed_by && (
            <>
              <dt>Reviewed by</dt>
              <dd>
                {request.reviewed_by} ({formatDateTime(request.reviewed_at)})
              </dd>
            </>
          )}
          {request.decided_by && (
            <>
              <dt>Decided by</dt>
              <dd>
                {request.decided_by} ({formatDateTime(request.decided_at)})
              </dd>
            </>
          )}
          {request.rejection_message && (
            <>
              <dt>Message to customer</dt>
              <dd>{request.rejection_message}</dd>
            </>
          )}
        </dl>
        {request.order_id && (
          <button type="button" className="button button--secondary" onClick={() => onOpenOrder(request.order_id as string)}>
            Open order {request.order_number}
          </button>
        )}
        {message && <Notice>{message}</Notice>}
        <FormError error={error} />
      </section>

      <section className="panel">
        <h2>Files</h2>
        <div className="table-wrap">
          <table className="table table--compact">
            <thead>
              <tr>
                <th scope="col">File</th>
                <th scope="col">Customer's choice</th>
                <th scope="col" className="table__amount">
                  Estimate
                </th>
                <th scope="col">
                  <span className="visually-hidden">Actions</span>
                </th>
              </tr>
            </thead>
            <tbody>
              {request.items.map((item) => (
                <tr key={item.id}>
                  <td>
                    <strong className="document-name">{item.name}</strong>
                    <span className="muted">
                      {" "}
                      {item.type_label}, {formatBytes(item.size_bytes)}
                      {item.page_count ? `, ${plural(item.page_count, "page")}` : ""}
                      {item.customer_pages ? `, customer says ${plural(item.customer_pages, "page")}` : ""}
                    </span>
                    {item.note && <p className="preserve-lines">Note: {item.note}</p>}
                  </td>
                  <td>
                    {item.service_name ?? <span className="muted">Not sure</span>}
                    {item.service_name && <span className="muted"> · {item.copies === 1 ? "1 copy" : `${item.copies} copies`}</span>}
                    {item.pricing_inputs && <ChoicesSummary inputs={item.pricing_inputs} />}
                  </td>
                  <td className="table__amount">
                    {item.estimate ?? <span className="muted">{UNPRICED_LABELS[item.unpriced_reason ?? ""] ?? "Unpriced"}</span>}
                  </td>
                  <td className="table__actions">
                    {canSeeDocuments && item.document_id && (
                      <div className="button-row button-row--tight">
                        {item.preview_pages > 0 && (
                          <button type="button" className="button button--secondary button--small button--icon" onClick={() => setPreviewing(item)}>
                            <Eye aria-hidden="true" size={14} />
                            Preview
                          </button>
                        )}
                        {item.document_status === "ready" && (
                          <button type="button" className="button button--secondary button--small button--icon" onClick={() => void download(item, true)}>
                            <FileDown aria-hidden="true" size={14} />
                            Print-ready PDF
                          </button>
                        )}
                        <button type="button" className="button button--secondary button--small button--icon" onClick={() => void download(item, false)}>
                          <Download aria-hidden="true" size={14} />
                          Original
                        </button>
                      </div>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {canSeeDocuments && <p className="muted">Previews appear once PrintFlow has prepared each file (usually within a minute).</p>}
      </section>

      {previewing && previewing.document_id && (
        <DocumentPreview
          key={previewing.id}
          documentId={previewing.document_id}
          name={previewing.name}
          pages={previewing.preview_pages}
          pageCount={previewing.page_count}
          explain={explain}
          onClose={() => setPreviewing(null)}
        />
      )}

      {pending && (
        <section className="panel">
          <h2>Decision</h2>
          <div className="button-row">
            {request.status === "submitted" && (
              <button type="button" className="button button--secondary" disabled={busy} onClick={() => void review()}>
                Start review
              </button>
            )}
            {canAccept && (
              <button type="button" className="button" onClick={() => setMode("accept")} disabled={mode === "accept"}>
                Accept and create order…
              </button>
            )}
            <button type="button" className="button button--danger" onClick={() => setMode("reject")} disabled={mode === "reject"}>
              Do not accept…
            </button>
          </div>
          {mode === "accept" && (
            <AcceptForm
              request={request}
              canAddCustomers={canAddCustomers}
              explain={explain}
              onCancel={() => setMode("none")}
              onDone={(updated) => {
                setRequest(updated);
                setMode("none");
                setMessage(`Accepted. Order ${updated.order_number} was created and the files are attached to it.`);
              }}
            />
          )}
          {mode === "reject" && (
            <RejectForm
              request={request}
              explain={explain}
              onCancel={() => setMode("none")}
              onDone={(updated) => {
                setRequest(updated);
                setMode("none");
                setMessage("Not accepted. The customer sees your message on their tracking page.");
              }}
            />
          )}
        </section>
      )}
    </>
  );
}

/** The customer's selections, e.g. "paper size: a4, colour: black_white, single-sided". */
function ChoicesSummary({ inputs }: { inputs: Record<string, unknown> }) {
  const parts: string[] = [];
  const selections = inputs.selections;
  if (selections && typeof selections === "object") {
    for (const [key, value] of Object.entries(selections as Record<string, unknown>)) {
      parts.push(`${key.replace(/_/g, " ")}: ${String(value).replace(/_/g, " ")}`);
    }
  }
  if (typeof inputs.colour_pages === "string") parts.push(`colour only on pages ${inputs.colour_pages.split(",").join(", ")}`);
  if (inputs.sides) parts.push(`${String(inputs.sides)}-sided`);
  if (inputs.pages) parts.push(`${String(inputs.pages)} pages`);
  if (inputs.width_mm && inputs.height_mm) parts.push(`${String(inputs.width_mm)} × ${String(inputs.height_mm)} mm`);
  if (inputs.quantity) parts.push(`quantity ${String(inputs.quantity)}`);
  if (Array.isArray(inputs.addons) && inputs.addons.length) parts.push(`${inputs.addons.length} extra(s)`);
  if (!parts.length) return null;
  return <p className="muted">{parts.join(", ")}</p>;
}

interface LineDraft {
  description: string;
  copies: string;
  useChoices: boolean;
  colour: ColourMode | "";
}

function AcceptForm({
  request,
  canAddCustomers,
  explain,
  onCancel,
  onDone,
}: {
  request: PortalRequest;
  canAddCustomers: boolean;
  explain: (error: unknown) => ErrorView;
  onCancel: () => void;
  onDone: (updated: PortalRequest) => void;
}) {
  const firstMatch = request.same_phone_customers[0];
  const [mode, setMode] = useState<CustomerMode>(firstMatch ? "existing" : "walk_in");
  const [customer, setCustomer] = useState<CustomerChoice | null>(
    firstMatch ? { id: firstMatch.id, full_name: firstMatch.full_name, phone: firstMatch.phone } : null,
  );
  const [fullName, setFullName] = useState(request.customer_name);
  const [phone, setPhone] = useState(request.phone);
  const [dueDate, setDueDate] = useState("");
  const [urgent, setUrgent] = useState(false);
  const [lines, setLines] = useState<Record<string, LineDraft>>(() =>
    Object.fromEntries(
      request.items.map((item) => [
        item.id,
        { description: item.name.slice(0, LIMITS.descriptionMax), copies: String(item.copies), useChoices: item.pricing_inputs !== null, colour: "" },
      ]),
    ),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);

  function setLine(itemId: string, change: Partial<LineDraft>) {
    setLines((current) => ({ ...current, [itemId]: { ...current[itemId], ...change } }));
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (mode === "existing" && !customer) {
      setError({ message: "Choose the customer.", items: [] });
      return;
    }
    const body = {
      customer: mode,
      customer_id: mode === "existing" ? customer?.id : undefined,
      full_name: mode === "existing" ? undefined : fullName,
      phone: mode === "new" ? phone : undefined,
      due_date: dueDate || undefined,
      is_urgent: urgent,
      lines: request.items.map((item): AcceptLine => {
        const line = lines[item.id];
        return {
          item_id: item.id,
          description: line.description,
          copies: Number.parseInt(line.copies, 10) || 1,
          use_customer_choices: line.useChoices,
          colour_mode: line.useChoices || !line.colour ? undefined : line.colour,
        };
      }),
    };
    setBusy(true);
    setError(null);
    try {
      onDone(await acceptRequest(request.id, body));
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  return (
    <form className="subpanel" onSubmit={submit} noValidate>
      <h3>Accept and create the order</h3>
      <fieldset className="choice-group">
        <legend>Customer</legend>
        <label className="checkbox">
          <input type="radio" name="customer-mode" checked={mode === "existing"} onChange={() => setMode("existing")} />
          Existing customer
        </label>
        {canAddCustomers && (
          <label className="checkbox">
            <input type="radio" name="customer-mode" checked={mode === "new"} onChange={() => setMode("new")} />
            New customer record
          </label>
        )}
        <label className="checkbox">
          <input type="radio" name="customer-mode" checked={mode === "walk_in"} onChange={() => setMode("walk_in")} />
          Walk-in (no customer record)
        </label>
      </fieldset>

      {mode === "existing" && (
        <>
          {request.same_phone_customers.length > 0 && (
            <fieldset className="choice-group">
              <legend>Customers with the same phone number</legend>
              {request.same_phone_customers.map((match) => (
                <label className="checkbox" key={match.id}>
                  <input
                    type="radio"
                    name="customer-match"
                    checked={customer?.id === match.id}
                    onChange={() => setCustomer({ id: match.id, full_name: match.full_name, phone: match.phone })}
                  />
                  {match.full_name} ({match.phone})
                </label>
              ))}
            </fieldset>
          )}
          <CustomerPicker idPrefix="portal-accept" selected={customer} onSelect={setCustomer} canAddCustomers={false} explain={explain} />
        </>
      )}
      {mode !== "existing" && (
        <div className="form-grid">
          <div className="field">
            <label htmlFor="accept-name">{mode === "new" ? "Full name" : "Walk-in name"}</label>
            <input id="accept-name" value={fullName} maxLength={100} onChange={(event) => setFullName(event.target.value)} />
          </div>
          {mode === "new" && (
            <div className="field">
              <label htmlFor="accept-phone">Phone number</label>
              <input id="accept-phone" type="tel" value={phone} maxLength={30} onChange={(event) => setPhone(event.target.value)} />
            </div>
          )}
        </div>
      )}

      <h4>Order lines (one per file)</h4>
      <p className="muted">The order is priced again with the current price list; the customer's estimate is not used.</p>
      {request.items.map((item) => {
        const line = lines[item.id];
        return (
          <fieldset className="subpanel" key={item.id}>
            <legend>{item.name}</legend>
            <div className="form-grid">
              <div className="field">
                <label htmlFor={`line-desc-${item.id}`}>Description</label>
                <input
                  id={`line-desc-${item.id}`}
                  value={line.description}
                  maxLength={LIMITS.descriptionMax}
                  onChange={(event) => setLine(item.id, { description: event.target.value })}
                />
              </div>
              <div className="field field--short">
                <label htmlFor={`line-copies-${item.id}`}>Copies</label>
                <input
                  id={`line-copies-${item.id}`}
                  inputMode="numeric"
                  value={line.copies}
                  onChange={(event) => setLine(item.id, { copies: event.target.value })}
                />
              </div>
            </div>
            {item.pricing_inputs !== null && (
              <label className="checkbox">
                <input type="checkbox" checked={line.useChoices} onChange={(event) => setLine(item.id, { useChoices: event.target.checked })} />
                Price with the customer's choice ({item.service_name})
              </label>
            )}
            {!line.useChoices && (
              <div className="field">
                <label htmlFor={`line-colour-${item.id}`}>Colour (unpriced line; price it on the order afterwards)</label>
                <select
                  id={`line-colour-${item.id}`}
                  value={line.colour}
                  onChange={(event) => setLine(item.id, { colour: event.target.value as ColourMode | "" })}
                >
                  <option value="">Choose…</option>
                  {COLOUR_MODE_OPTIONS.map((option) => (
                    <option key={option.value} value={option.value}>
                      {option.label}
                    </option>
                  ))}
                </select>
              </div>
            )}
          </fieldset>
        );
      })}

      <div className="form-grid">
        <div className="field">
          <label htmlFor="accept-due">Collection date (optional)</label>
          <input id="accept-due" type="date" value={dueDate} onChange={(event) => setDueDate(event.target.value)} />
        </div>
        <label className="checkbox form-grid__checkbox">
          <input type="checkbox" checked={urgent} onChange={(event) => setUrgent(event.target.checked)} />
          Urgent
        </label>
      </div>
      <FormError error={error} />
      <div className="button-row">
        <button type="submit" className="button" disabled={busy}>
          {busy ? "Creating order…" : "Accept and create order"}
        </button>
        <button type="button" className="button button--secondary" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}

function RejectForm({
  request,
  explain,
  onCancel,
  onDone,
}: {
  request: PortalRequest;
  explain: (error: unknown) => ErrorView;
  onCancel: () => void;
  onDone: (updated: PortalRequest) => void;
}) {
  const [text, setText] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      onDone(await rejectRequest(request.id, text));
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  return (
    <form className="confirm" role="alertdialog" aria-labelledby="reject-title" onSubmit={submit} noValidate>
      <p id="reject-title">
        Do not accept request <strong>{request.reference}</strong>? This is final. The customer sees your message on
        their tracking page.
      </p>
      <div className="field">
        <label htmlFor="reject-message">Message for the customer</label>
        <textarea id="reject-message" rows={3} maxLength={MESSAGE_MAX_LENGTH} value={text} onChange={(event) => setText(event.target.value)} />
      </div>
      <FormError error={error} />
      <div className="button-row">
        <button type="submit" className="button button--danger" disabled={busy}>
          {busy ? "Saving…" : "Do not accept"}
        </button>
        <button type="button" className="button button--secondary" disabled={busy} onClick={onCancel}>
          Cancel
        </button>
      </div>
    </form>
  );
}
