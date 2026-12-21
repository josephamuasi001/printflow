import { useState, type FormEvent } from "react";

import { setupOwner, type SetupResponse } from "../api/auth";
import { ApiError } from "../api/client";
import { SHOP_LIMITS } from "../api/shop";
import { AuthCard, describeError, Field, FormError, PASSWORD_HINT, type ErrorView } from "../components/Form";

interface Props {
  onDone: (result: SetupResponse) => void;
  /** M2: back to Choose your shop (only when this PC has other shops). */
  onSwitchShop?: () => void;
}

type Step = 0 | 1 | 2;
const STEP_TITLES = ["Your shop", "Order numbers", "Your owner account"] as const;

// Server error codes that belong to the first two steps; anything else is about the account.
const SHOP_ERRORS = new Set([
  "name_required",
  "invalid_name",
  "invalid_phone",
  "invalid_location",
  "invalid_momo_number",
  "invalid_momo_name",
  "momo_number_required",
]);

/** Four letters from the shop's name: its initials first, then the following letters. */
export function suggestCode(name: string): string {
  const words = name.toUpperCase().replace(/[^A-Z ]/g, " ").split(" ").filter(Boolean);
  const initials = words.map((word) => word[0]).join("");
  const rest = words.map((word) => word.slice(1)).join("");
  return (initials + rest).slice(0, 4);
}

function cleanCode(value: string): string {
  return value.toUpperCase().replace(/[^A-Z]/g, "").slice(0, 4);
}

/** First run only: create the shop and its Owner/Admin account in three short steps. */
export function SetupScreen({ onDone, onSwitchShop }: Props) {
  const [step, setStep] = useState<Step>(0);

  const [shopName, setShopName] = useState("");
  const [phone, setPhone] = useState("");
  const [location, setLocation] = useState("");
  const [momoNumber, setMomoNumber] = useState("");
  const [momoName, setMomoName] = useState("");

  const [code, setCode] = useState("");
  const [codeTouched, setCodeTouched] = useState(false);
  const [starter, setStarter] = useState(true);

  const [fullName, setFullName] = useState("");
  const [username, setUsername] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");

  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  const shownCode = codeTouched ? code : suggestCode(shopName);
  const year = new Date().getFullYear();

  function problem(message: string) {
    setError({ message, items: [] });
  }

  function goTo(next: Step) {
    setError(null);
    setStep(next);
  }

  function next(event: FormEvent) {
    event.preventDefault();
    if (step === 0) {
      if (shopName.trim().length < 2) return problem("Enter your shop's name (at least 2 characters).");
      if (momoName.trim() && !momoNumber.trim()) return problem("Enter the Mobile Money number that goes with the account name.");
      return goTo(1);
    }
    if (step === 1) {
      if (shownCode.length !== 4) return problem("The order code must be exactly four letters, A to Z.");
      return goTo(2);
    }
    void create();
  }

  async function create() {
    if (password !== confirm) return problem("The two passwords do not match.");
    setBusy(true);
    setError(null);
    try {
      onDone(
        await setupOwner({
          username,
          full_name: fullName,
          password,
          shop: {
            name: shopName,
            phone: phone || null,
            location: location || null,
            momo_number: momoNumber || null,
            momo_name: momoName || null,
            order_code: shownCode,
            starter_catalogue: starter,
          },
        }),
      );
    } catch (caught) {
      // Show the error on the step where it can be fixed.
      if (caught instanceof ApiError && caught.code && SHOP_ERRORS.has(caught.code)) setStep(0);
      else if (caught instanceof ApiError && caught.code === "invalid_order_number_code") setStep(1);
      setError(describeError(caught));
      setBusy(false);
    }
  }

  return (
    <AuthCard title="Create your shop">
      <ol className="setup-steps" aria-label="Setup steps">
        {STEP_TITLES.map((title, index) => (
          <li
            key={title}
            className={index === step ? "setup-steps__step setup-steps__step--current" : index < step ? "setup-steps__step setup-steps__step--done" : "setup-steps__step"}
            aria-current={index === step ? "step" : undefined}
          >
            {title}
          </li>
        ))}
      </ol>
      <h3 className="setup-step-title">
        Step {step + 1} of 3: {STEP_TITLES[step]}
      </h3>

      <form onSubmit={next} noValidate>
        {step === 0 && (
          <>
            <p className="auth-card__intro">
              This PC becomes your shop's PrintFlow. Your details stay on this PC and appear on receipts and on the page
              customers use to send files. You can change them later in Settings.
            </p>
            <Field id="shop_name" label="Shop name" value={shopName} onChange={setShopName} autoComplete="organization" autoFocus maxLength={SHOP_LIMITS.name} />
            <Field id="shop_phone" label="Phone number (optional)" type="tel" value={phone} onChange={setPhone} autoComplete="off" maxLength={SHOP_LIMITS.phone} required={false} />
            <Field id="shop_location" label="Location (optional)" value={location} onChange={setLocation} autoComplete="off" maxLength={SHOP_LIMITS.location} required={false} hint="Where customers find you, for example the street or a landmark." />
            <Field
              id="momo_number"
              label="Mobile Money number (optional)"
              type="tel"
              value={momoNumber}
              onChange={setMomoNumber}
              autoComplete="off"
              maxLength={SHOP_LIMITS.phone}
              required={false}
              hint="The number customers pay to. You can add it later."
            />
            <Field id="momo_name" label="Mobile Money account name (optional)" value={momoName} onChange={setMomoName} autoComplete="off" maxLength={SHOP_LIMITS.momo_name} required={false} />
          </>
        )}

        {step === 1 && (
          <>
            <p className="auth-card__intro">
              Every order gets a number made from the year, four letters for your shop and a counter. Pick letters your
              customers will recognise. They cannot change once this year has orders.
            </p>
            <Field
              id="order_code"
              label="Four-letter shop code"
              value={shownCode}
              onChange={(value) => {
                setCodeTouched(true);
                setCode(cleanCode(value));
                setError(null);
              }}
              autoComplete="off"
              autoFocus
              maxLength={4}
              hint="Letters A to Z only."
            />
            <p className="setup-example" aria-live="polite">
              Your first order will be <strong>PF-{year}-{shownCode.padEnd(4, "_")}-000001</strong>
            </p>
            <label className="checkbox setup-starter">
              <input type="checkbox" checked={starter} onChange={(event) => setStarter(event.target.checked)} />
              <span>
                Start with common services and paper names (printing on A4, A3 and A2, scanning, typing, binding,
                lamination, banners). <strong>No prices are added</strong>: you enter every price yourself, and you can
                rename or remove anything.
              </span>
            </label>
          </>
        )}

        {step === 2 && (
          <>
            <p className="auth-card__intro">
              Create the Owner/Admin account. It manages employees, settings, prices, reports and backups. You add other
              staff after signing in.
            </p>
            <Field id="full_name" label="Full name" value={fullName} onChange={setFullName} autoComplete="off" autoFocus maxLength={100} />
            <Field
              id="username"
              label="Username"
              value={username}
              onChange={setUsername}
              autoComplete="off"
              maxLength={32}
              hint="3-32 characters: letters, digits, dot, underscore or hyphen."
            />
            <Field id="password" label="Password" type="password" value={password} onChange={setPassword} autoComplete="new-password" hint={PASSWORD_HINT} />
            <Field id="confirm" label="Confirm password" type="password" value={confirm} onChange={setConfirm} autoComplete="new-password" />
          </>
        )}

        <FormError error={error} />
        <div className="button-row setup-actions">
          {step > 0 && (
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => goTo((step - 1) as Step)}>
              Back
            </button>
          )}
          <button type="submit" className="button" disabled={busy}>
            {step < 2 ? "Next" : busy ? "Creating your shop…" : "Create shop"}
          </button>
        </div>
      </form>
      {onSwitchShop && step === 0 && (
        <button type="button" className="link-button" disabled={busy} onClick={onSwitchShop}>
          Back to the shops on this PC
        </button>
      )}
    </AuthCard>
  );
}
