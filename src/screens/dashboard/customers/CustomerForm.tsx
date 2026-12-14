import { useState, type FormEvent } from "react";

import {
  createCustomer,
  FULL_NAME_MAX_LENGTH,
  PHONE_MAX_LENGTH,
  updateCustomer,
  type CustomerRecord,
  type CustomerSaveResult,
} from "../../../api/customers";
import { Field, FormError, type ErrorView } from "../../../components/Form";

export const PHONE_HINT =
  "Type it the way you want it shown, e.g. 024 123 4567 or +233 24 123 4567. 9-15 digits; spaces, dashes, dots and brackets are fine.";

interface Props {
  /** Absent = add a new customer. */
  record?: CustomerRecord;
  explain: (error: unknown) => ErrorView;
  onSaved: (result: CustomerSaveResult) => void;
  onCancel?: () => void;
}

/**
 * Add or edit a customer's name and phone number. The backend checks the
 * rules (name 1-100 characters, phone 9-15 digits) and keeps the phone
 * exactly as typed; this form only shows its answers.
 */
export function CustomerForm({ record, explain, onSaved, onCancel }: Props) {
  const editing = record !== undefined;
  const [fullName, setFullName] = useState(record?.full_name ?? "");
  const [phone, setPhone] = useState(record?.phone ?? "");
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  const nameChanged = editing && fullName.trim() !== record.full_name;
  const phoneChanged = editing && phone.trim() !== record.phone;
  const unchanged = editing && !nameChanged && !phoneChanged;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!fullName.trim() || !phone.trim()) {
      setError({ message: "Enter the customer's full name and phone number.", items: [] });
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const result = editing
        ? await updateCustomer(record.id, {
            ...(nameChanged ? { full_name: fullName } : {}),
            ...(phoneChanged ? { phone } : {}),
          })
        : await createCustomer({ full_name: fullName, phone });
      setBusy(false);
      onSaved(result);
    } catch (caught) {
      setError(explain(caught));
      setBusy(false);
    }
  }

  const prefix = editing ? "edit_customer" : "new_customer";
  return (
    <form onSubmit={submit} noValidate>
      <Field
        id={`${prefix}_full_name`}
        label="Full name"
        value={fullName}
        onChange={setFullName}
        autoComplete="off"
        autoFocus={!editing}
        maxLength={FULL_NAME_MAX_LENGTH}
      />
      <Field
        id={`${prefix}_phone`}
        label="Phone number"
        type="tel"
        value={phone}
        onChange={setPhone}
        autoComplete="off"
        maxLength={PHONE_MAX_LENGTH}
        hint={PHONE_HINT}
      />
      <FormError error={error} />
      <div className="button-row">
        <button type="submit" className="button" disabled={busy || unchanged}>
          {busy ? "Saving…" : editing ? "Save changes" : "Add customer"}
        </button>
        {onCancel && (
          <button type="button" className="button button--secondary" onClick={onCancel} disabled={busy}>
            Cancel
          </button>
        )}
      </div>
    </form>
  );
}
