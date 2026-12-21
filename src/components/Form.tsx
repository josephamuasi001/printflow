/**
 * Small form building blocks shared by the sign-in and dashboard screens.
 * No inline style attributes anywhere: the Content Security Policy blocks them.
 */

import { useEffect, useRef, type ReactNode } from "react";

import { ApiError } from "../api/client";

export interface ErrorView {
  message: string;
  items: string[];
}

const FIELD_NAMES: Record<string, string> = {
  username: "Username",
  full_name: "Full name",
  password: "Password",
  current_password: "Current password",
  new_password: "New password",
  recovery_code: "Recovery code",
  temporary_password: "Temporary password",
  role: "Role",
  phone: "Phone number",
  description: "Description",
  copies: "Copies",
  colour_mode: "Colour",
  notes: "Notes",
  due_date: "Collection date",
  walk_in_name: "Walk-in name",
  customer_notes: "Customer notes",
  reason: "Reason",
  code: "Shop code",
  order_code: "Shop code",
  location: "Location",
  momo_number: "Mobile Money number",
  momo_name: "Mobile Money account name",
  version: "Version",
};

/** Turn any error into a message plus optional bullet points. */
export function describeError(error: unknown): ErrorView {
  if (!(error instanceof ApiError)) {
    return { message: "Something went wrong. Please try again.", items: [] };
  }
  const items: string[] = [];
  if (Array.isArray(error.details)) {
    for (const detail of error.details) {
      if (detail && typeof detail === "object" && "message" in detail) {
        const location = "location" in detail && Array.isArray(detail.location) ? detail.location : [];
        const field = FIELD_NAMES[String(location[location.length - 1])];
        items.push(field ? `${field}: ${String(detail.message)}` : String(detail.message));
      }
    }
  }
  const message = error.code === "validation_error" ? "Please check the form." : error.message;
  return { message, items };
}

export function FormError({ error }: { error: ErrorView | null }) {
  const box = useRef<HTMLDivElement>(null);
  // Make sure a new error is visible, even at the bottom of a long page.
  useEffect(() => {
    if (error) box.current?.scrollIntoView({ block: "nearest" });
  }, [error]);
  if (!error) return null;
  return (
    <div className="form-error" role="alert" ref={box}>
      <p>{error.message}</p>
      {error.items.length > 0 && (
        <ul>
          {error.items.map((item) => (
            <li key={item}>{item}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

export function Notice({ children }: { children: ReactNode }) {
  return (
    <p className="notice" role="status">
      {children}
    </p>
  );
}

interface FieldProps {
  id: string;
  label: string;
  value: string;
  onChange: (value: string) => void;
  type?: "text" | "password" | "tel" | "search";
  autoComplete: string;
  hint?: string;
  autoFocus?: boolean;
  maxLength?: number;
  required?: boolean;
}

export function Field({ id, label, value, onChange, type = "text", autoComplete, hint, autoFocus, maxLength, required = true }: FieldProps) {
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <input
        id={id}
        name={id}
        type={type}
        value={value}
        onChange={(event) => onChange(event.target.value)}
        autoComplete={autoComplete}
        autoCapitalize="off"
        spellCheck={false}
        autoFocus={autoFocus}
        maxLength={maxLength}
        required={required}
        aria-describedby={hint ? `${id}-hint` : undefined}
      />
      {hint && (
        <p className="field__hint" id={`${id}-hint`}>
          {hint}
        </p>
      )}
    </div>
  );
}

interface SelectFieldProps<T extends string> {
  id: string;
  label: string;
  value: T;
  options: { value: T; label: string }[];
  onChange: (value: T) => void;
  hint?: string;
}

export function SelectField<T extends string>({ id, label, value, options, onChange, hint }: SelectFieldProps<T>) {
  return (
    <div className="field">
      <label htmlFor={id}>{label}</label>
      <select
        id={id}
        name={id}
        value={value}
        onChange={(event) => onChange(event.target.value as T)}
        aria-describedby={hint ? `${id}-hint` : undefined}
      >
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
      {hint && (
        <p className="field__hint" id={`${id}-hint`}>
          {hint}
        </p>
      )}
    </div>
  );
}

export function AuthCard({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="auth-card" aria-labelledby="auth-card-title">
      <h2 id="auth-card-title">{title}</h2>
      {children}
    </section>
  );
}

export const PASSWORD_HINT = "At least 10 characters. Avoid common passwords and your name or username.";
