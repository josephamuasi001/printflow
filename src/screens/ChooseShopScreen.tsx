import { Check, Plus, Store } from "lucide-react";
import { useState } from "react";

import type { LocalShop } from "../api/backend";
import { AuthCard, FormError, type ErrorView } from "../components/Form";

interface Props {
  shops: LocalShop[];
  current: string;
  /** The open shop's backend is ready, so choosing it again needs no restart. */
  currentReady: boolean;
  onOpen: (shopId: string) => Promise<void>;
  onCreate: () => Promise<void>;
  /** Shown only when there is an open shop to go back to. */
  onCancel?: () => void;
}

function label(shop: LocalShop): string {
  return shop.name ?? "Shop not set up yet";
}

/**
 * M2: the shops on this PC. Each has its own staff, prices, orders and
 * documents; opening one closes the other. Names only: nothing else about a
 * shop is visible before signing in.
 */
export function ChooseShopScreen({ shops, current, currentReady, onOpen, onCreate, onCancel }: Props) {
  const [busy, setBusy] = useState(false);
  const [confirmCreate, setConfirmCreate] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);

  async function run(action: () => Promise<void>) {
    setBusy(true);
    setError(null);
    try {
      await action();
    } catch (caught) {
      setError({ message: caught instanceof Error ? caught.message : String(caught), items: [] });
      setBusy(false);
    }
  }

  return (
    <AuthCard title="Choose your shop">
      <p className="auth-card__intro">
        Each shop on this PC has its own staff, prices, orders and files. Nothing is shared between shops.
      </p>
      <ul className="shop-choices" aria-label="Shops on this PC">
        {shops.map((shop) => {
          const isCurrent = shop.id === current;
          return (
            <li key={shop.id}>
              <button
                type="button"
                className={isCurrent ? "shop-choice shop-choice--current" : "shop-choice"}
                disabled={busy}
                onClick={() => void run(() => (isCurrent && currentReady && onCancel ? Promise.resolve(onCancel()) : onOpen(shop.id)))}
              >
                <Store size={20} aria-hidden="true" />
                <span className="shop-choice__name">{label(shop)}</span>
                {isCurrent && (
                  <span className="shop-choice__badge">
                    <Check size={14} aria-hidden="true" /> Open now
                  </span>
                )}
              </button>
            </li>
          );
        })}
      </ul>

      {confirmCreate ? (
        <div className="shop-create-confirm" role="group" aria-label="Create a new shop">
          <p>
            A new shop starts empty: you will create its owner account, order code and prices. The other shops stay on
            this PC, unchanged.
          </p>
          <div className="button-row">
            <button type="button" className="button" disabled={busy} onClick={() => void run(onCreate)}>
              {busy ? "Creating…" : "Yes, create a new shop"}
            </button>
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirmCreate(false)}>
              Cancel
            </button>
          </div>
        </div>
      ) : (
        <button type="button" className="button button--secondary button--full" disabled={busy} onClick={() => setConfirmCreate(true)}>
          <Plus size={16} aria-hidden="true" /> Create a new shop
        </button>
      )}

      <FormError error={error} />
      {onCancel && !confirmCreate && (
        <button type="button" className="link-button" disabled={busy} onClick={onCancel}>
          Back
        </button>
      )}
    </AuthCard>
  );
}
