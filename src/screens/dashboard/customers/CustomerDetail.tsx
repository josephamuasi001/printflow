import { ArrowLeft } from "lucide-react";
import { useEffect, useState } from "react";

import {
  archiveCustomer,
  getCustomer,
  unarchiveCustomer,
  type CustomerRecord,
  type SamePhoneCustomer,
} from "../../../api/customers";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";
import { CustomerForm } from "./CustomerForm";

interface Props {
  customerId: string;
  /** Already-known details, shown while the latest ones load. */
  record?: CustomerRecord;
  /** Message to show on arrival, e.g. "Customer added." */
  message?: string | null;
  /** Other customers with the same phone, from the save that led here. */
  samePhone?: SamePhoneCustomer[];
  /** customers.manage: edit, archive and restore. */
  canManage: boolean;
  explain: (error: unknown) => ErrorView;
  onOpenCustomer: (id: string) => void;
  /** The customer changed: the list should reload when shown again. */
  onChanged: () => void;
  onBack: () => void;
}

/** One customer: details, editing, and archive/restore. */
export function CustomerDetail({
  customerId,
  record: known,
  message: initialMessage = null,
  samePhone: initialSame = [],
  canManage,
  explain,
  onOpenCustomer,
  onChanged,
  onBack,
}: Props) {
  const [record, setRecord] = useState<CustomerRecord | null>(known ?? null);
  const [message, setMessage] = useState<string | null>(initialMessage);
  const [samePhone, setSamePhone] = useState<SamePhoneCustomer[]>(initialSame);
  const [loadError, setLoadError] = useState<ErrorView | null>(null);

  // Show the latest saved details (someone else may have edited them).
  useEffect(() => {
    let current = true;
    getCustomer(customerId).then(
      (fresh) => {
        if (current) setRecord(fresh);
      },
      (error: unknown) => {
        if (current) setLoadError(explain(error));
      },
    );
    return () => {
      current = false;
    };
  }, [customerId, explain]);

  function updated(next: CustomerRecord, text: string, same: SamePhoneCustomer[] = []) {
    setRecord(next);
    setMessage(text);
    setSamePhone(same);
    onChanged();
  }

  const back = (
    <button type="button" className="button button--secondary button--icon back-button" onClick={onBack}>
      <ArrowLeft aria-hidden="true" size={16} />
      All customers
    </button>
  );

  if (record === null) {
    return (
      <>
        {back}
        <FormError error={loadError} />
        {!loadError && (
          <p className="muted" role="status">
            Loading customer…
          </p>
        )}
      </>
    );
  }

  return (
    <>
      {back}

      <section className="panel">
        <h2>{record.full_name}</h2>
        <span className="badges">
          {record.is_active ? <span className="badge badge--ok">Active</span> : <span className="badge">Archived</span>}
        </span>
        {message && <Notice>{message}</Notice>}
        <SamePhoneHint customers={samePhone} onOpen={onOpenCustomer} />
        <FormError error={loadError} />
        <dl className="details">
          <dt>Phone number</dt>
          <dd>{record.phone}</dd>
          <dt>Added</dt>
          <dd>{formatDateTime(record.created_at)}</dd>
          <dt>Last changed</dt>
          <dd>{formatDateTime(record.updated_at)}</dd>
          {record.archived_at && (
            <>
              <dt>Archived</dt>
              <dd>{formatDateTime(record.archived_at)}</dd>
            </>
          )}
        </dl>
        <p className="muted">This customer's orders will be listed here once the order screens are added.</p>
      </section>

      {canManage && record.is_active && (
        <section className="panel narrow">
          <h2>Edit details</h2>
          <CustomerForm
            key={`${record.id}-${record.updated_at}`}
            record={record}
            explain={explain}
            onSaved={(result) => updated(result.customer, "Changes saved.", result.same_phone)}
          />
        </section>
      )}

      {canManage && <ArchivePanel record={record} explain={explain} onUpdated={updated} />}
    </>
  );
}

function SamePhoneHint({ customers, onOpen }: { customers: SamePhoneCustomer[]; onOpen: (id: string) => void }) {
  if (customers.length === 0) return null;
  return (
    <div className="warning" role="status">
      <p className="warning__title">Other customers have the same phone number:</p>
      <ul className="plain-list">
        {customers.map((other) => (
          <li key={other.id}>
            <button type="button" className="inline-link" onClick={() => onOpen(other.id)}>
              {other.full_name}
            </button>{" "}
            <span className="muted">{other.phone}</span>
          </li>
        ))}
      </ul>
      <p>That is allowed (for example a parent and a student). Check that the same person was not added twice.</p>
    </div>
  );
}

interface ArchiveProps {
  record: CustomerRecord;
  explain: (error: unknown) => ErrorView;
  onUpdated: (record: CustomerRecord, message: string) => void;
}

function ArchivePanel({ record, explain, onUpdated }: ArchiveProps) {
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  async function run(action: "archive" | "restore") {
    setBusy(true);
    setError(null);
    try {
      if (action === "archive") {
        onUpdated(await archiveCustomer(record.id), "Customer archived. Their details and orders are kept.");
      } else {
        onUpdated(await unarchiveCustomer(record.id), "Customer restored.");
      }
    } catch (caught) {
      setError(explain(caught));
    }
    setConfirming(false);
    setBusy(false);
  }

  return (
    <section className="panel">
      <h2>Archive</h2>
      {!record.is_active && (
        <div className="status-row">
          <p>This customer is archived: hidden from searches and new orders, but nothing is deleted.</p>
          <button type="button" className="button" disabled={busy} onClick={() => void run("restore")}>
            {busy ? "Restoring…" : "Restore customer"}
          </button>
        </div>
      )}

      {record.is_active && !confirming && (
        <div className="status-row">
          <p>Archive a customer you no longer need in searches. Their details and orders are kept and can be restored.</p>
          <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirming(true)}>
            Archive…
          </button>
        </div>
      )}

      {record.is_active && confirming && (
        <div className="confirm" role="alertdialog" aria-labelledby="confirm-archive">
          <p id="confirm-archive">
            Archive <strong>{record.full_name}</strong>? They will no longer appear in searches or be available for new
            orders until restored.
          </p>
          <div className="button-row">
            <button type="button" className="button button--danger" disabled={busy} onClick={() => void run("archive")}>
              {busy ? "Archiving…" : "Yes, archive"}
            </button>
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirming(false)}>
              Cancel
            </button>
          </div>
        </div>
      )}

      <FormError error={error} />
    </section>
  );
}
