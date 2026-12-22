import { Store } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import { ApiError } from "../../api/client";
import {
  DEFAULT_PORTAL_COLOUR,
  getGettingStarted,
  getShop,
  PORTAL_COLOURS,
  saveShop,
  setGettingStartedHidden,
  SHOP_LIMITS,
  type GettingStarted,
  type ShopProfile,
} from "../../api/shop";
import { describeError, Field, FormError, Notice, type ErrorView } from "../../components/Form";
import { MoveOffSection } from "./MoveOffSection";
import { UpdatesSection } from "./UpdatesSection";

interface Props {
  refreshMe: () => Promise<void>;
  /** The shop's name changed: the app's name shows it. */
  onShopChanged: (profile: ShopProfile) => void;
  /** M3: the checked copy is made; sign out, remove the shop, choose a shop. */
  onMovedOff: (copyPath: string) => Promise<void>;
}

type Draft = Record<"name" | "phone" | "location" | "momo_number" | "momo_name" | "receipt_footer" | "portal_colour", string>;

function draftOf(profile: ShopProfile): Draft {
  return {
    name: profile.name ?? "",
    phone: profile.phone ?? "",
    location: profile.location ?? "",
    momo_number: profile.momo_number ?? "",
    momo_name: profile.momo_name ?? "",
    receipt_footer: profile.receipt_footer ?? "",
    portal_colour: profile.portal_colour ?? "",
  };
}

/**
 * Settings (S1): the shop's own details. Any print shop installs PrintFlow;
 * these are what the app, receipts and the customer pages show. Owner/Admin
 * only (settings.manage); changes are audited.
 */
export function SettingsPage({ refreshMe, onShopChanged, onMovedOff }: Props) {
  const [saved, setSaved] = useState<ShopProfile | null>(null);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const explain = useCallback(
    (caught: unknown) => {
      if (caught instanceof ApiError && caught.status === 403 && caught.code === "forbidden") void refreshMe();
      return describeError(caught);
    },
    [refreshMe],
  );

  useEffect(() => {
    let active = true;
    getShop()
      .then((profile) => {
        if (!active) return;
        setSaved(profile);
        setDraft(draftOf(profile));
      })
      .catch((caught: unknown) => active && setError(explain(caught)));
    return () => {
      active = false;
    };
  }, [explain]);

  function set(field: keyof Draft) {
    return (value: string) => setDraft((current) => (current ? { ...current, [field]: value } : current));
  }

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!draft) return;
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const profile = await saveShop({
        name: draft.name,
        phone: draft.phone || null,
        location: draft.location || null,
        momo_number: draft.momo_number || null,
        momo_name: draft.momo_name || null,
        receipt_footer: draft.receipt_footer || null,
        portal_colour: draft.portal_colour || null,
      });
      const first = !saved?.set_up;
      setSaved(profile);
      setDraft(draftOf(profile));
      setMessage(first ? `Welcome, ${profile.name}! Your shop's details are saved.` : "Shop details saved.");
      onShopChanged(profile);
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  if (!draft) return error ? <FormError error={error} /> : <p className="muted">Loading the shop's details…</p>;

  return (
    <section className="panel shop-details" aria-labelledby="shop-details-title">
      <h2 id="shop-details-title">
        <Store aria-hidden="true" size={20} /> Shop details
      </h2>
      <p className="muted">
        Your print shop's name and contacts. PrintFlow shows them to your staff, on receipts and to customers who send
        files. Only the name is required.
      </p>
      {!saved?.set_up && (
        <Notice>Start by giving your shop's name. You can change everything here later.</Notice>
      )}
      {message && <Notice>{message}</Notice>}
      <form onSubmit={submit} noValidate>
        <div className="form-grid">
          <Field id="shop-name" label="Shop name" value={draft.name} onChange={set("name")} autoComplete="organization" maxLength={SHOP_LIMITS.name} autoFocus={!saved?.set_up} />
          <Field id="shop-phone" label="Phone (optional)" type="tel" value={draft.phone} onChange={set("phone")} autoComplete="tel" maxLength={SHOP_LIMITS.phone} required={false} />
          <Field
            id="shop-location"
            label="Location (optional)"
            value={draft.location}
            onChange={set("location")}
            autoComplete="street-address"
            maxLength={SHOP_LIMITS.location}
            required={false}
            hint="Where customers find you, e.g. Osu, Oxford Street."
          />
        </div>
        <h3>Mobile Money</h3>
        <p className="muted">
          The number customers send payments to, as it shows on their phone when they pay. With both the number and the
          account name, customers ordering from their phones can choose to pay by MoMo.
        </p>
        <div className="form-grid">
          <Field id="shop-momo-number" label="MoMo number (optional)" type="tel" value={draft.momo_number} onChange={set("momo_number")} autoComplete="off" maxLength={SHOP_LIMITS.phone} required={false} />
          <Field id="shop-momo-name" label="MoMo account name (optional)" value={draft.momo_name} onChange={set("momo_name")} autoComplete="off" maxLength={SHOP_LIMITS.momo_name} required={false} />
        </div>
        <h3>Receipts</h3>
        <div className="form-grid">
          <Field
            id="shop-receipt-footer"
            label="Message at the bottom of receipts (optional)"
            value={draft.receipt_footer}
            onChange={set("receipt_footer")}
            autoComplete="off"
            maxLength={SHOP_LIMITS.receipt_footer}
            required={false}
            hint="e.g. Thank you for printing with us!"
          />
        </div>
        <h3>Customer page colour</h3>
        <p className="muted">The colour of the buttons and highlights on the page customers use to send files.</p>
        <div className="colour-choices" role="radiogroup" aria-label="Customer page colour">
          {PORTAL_COLOURS.map((colour) => {
            const chosen = (draft.portal_colour || DEFAULT_PORTAL_COLOUR).toUpperCase() === colour.value;
            return (
              <button
                key={colour.value}
                type="button"
                role="radio"
                aria-checked={chosen}
                className={chosen ? `colour-swatch colour-swatch--${colour.name.toLowerCase()} colour-swatch--chosen` : `colour-swatch colour-swatch--${colour.name.toLowerCase()}`}
                title={colour.name}
                aria-label={colour.name}
                onClick={() => setDraft({ ...draft, portal_colour: colour.value === DEFAULT_PORTAL_COLOUR ? "" : colour.value })}
              />
            );
          })}
          <label className="colour-own">
            <input
              type="color"
              value={(draft.portal_colour || DEFAULT_PORTAL_COLOUR).toLowerCase()}
              onChange={(event) => setDraft({ ...draft, portal_colour: event.target.value.toUpperCase() })}
            />
            Your own
          </label>
        </div>
        <FormError error={error} />
        <div className="button-row">
          <button type="submit" className="button" disabled={busy}>
            {busy ? "Saving…" : "Save shop details"}
          </button>
        </div>
      </form>
      <ShowGettingStarted />
      <UpdatesSection />
      <MoveOffSection shopName={saved?.name ?? null} onMovedOff={onMovedOff} />
    </section>
  );
}

/** S4: bring back the getting-started list the owner hid, while steps remain. */
function ShowGettingStarted() {
  const [status, setStatus] = useState<GettingStarted | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [shown, setShown] = useState(false);

  useEffect(() => {
    let active = true;
    getGettingStarted()
      .then((next) => active && setStatus(next))
      .catch(() => undefined);
    return () => {
      active = false;
    };
  }, []);

  if (shown) return <Notice>The getting-started list is back on the Dashboard.</Notice>;
  if (!status || !status.hidden || status.complete) return null;

  async function show() {
    setError(null);
    try {
      setStatus(await setGettingStartedHidden(false));
      setShown(true);
    } catch (caught) {
      setError(describeError(caught));
    }
  }

  return (
    <div className="getting-started-show">
      <h3>Getting started</h3>
      <p className="muted">You hid the list of steps to get your shop ready. Some steps are not done yet.</p>
      <FormError error={error} />
      <button type="button" className="button button--secondary" onClick={() => void show()}>
        Show it on the Dashboard again
      </button>
    </div>
  );
}
