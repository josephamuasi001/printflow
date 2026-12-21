import { Check, FolderInput, Plus, Store } from "lucide-react";
import { useState } from "react";

import type { LocalShop, ShopCopy } from "../api/backend";
import { AuthCard, FormError, Notice, type ErrorView } from "../components/Form";
import { formatDateTime } from "../utils/format";

interface Props {
  shops: LocalShop[];
  current: string;
  /** The open shop's backend is ready, so choosing it again needs no restart. */
  currentReady: boolean;
  onOpen: (shopId: string) => Promise<void>;
  onCreate: () => Promise<void>;
  /** Shown only when there is an open shop to go back to. */
  onCancel?: () => void;
  /** M3: what happened to a shop that was moved off, if anything. */
  notice?: string | null;
  onListCopies: () => Promise<ShopCopy[]>;
  onBringIn: (copyPath: string) => Promise<void>;
}

function megabytes(bytes: number): string {
  return `${Math.max(0.1, bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function label(shop: LocalShop): string {
  return shop.name ?? "Shop not set up yet";
}

/**
 * M2: the shops on this PC. Each has its own staff, prices, orders and
 * documents; opening one closes the other. Names only: nothing else about a
 * shop is visible before signing in.
 */
export function ChooseShopScreen({ shops, current, currentReady, onOpen, onCreate, onCancel, notice, onListCopies, onBringIn }: Props) {
  const [busy, setBusy] = useState(false);
  const [confirmCreate, setConfirmCreate] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const [copies, setCopies] = useState<ShopCopy[] | null>(null);

  function findCopies() {
    void run(async () => {
      setCopies(await onListCopies());
      setBusy(false);
    });
  }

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
      {notice && <Notice>{notice}</Notice>}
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

      {copies === null ? (
        <button type="button" className="link-button" disabled={busy} onClick={findCopies}>
          <FolderInput size={15} aria-hidden="true" /> Bring in a shop from a copy
        </button>
      ) : (
        <div className="shop-copies" role="group" aria-label="Shop copies found">
          <h3>Shop copies on the Desktop and USB drives</h3>
          {copies.length === 0 ? (
            <p className="muted">No shop copies found. Plug in the USB drive with the copy, then look again.</p>
          ) : (
            <ul>
              {copies.map((copy) => (
                <li key={copy.path} className="shop-copy">
                  <span>
                    <strong>{copy.shopName}</strong>
                    <span className="muted">
                      {" "}
                      copied {copy.createdAt ? formatDateTime(copy.createdAt) : ""} · {megabytes(copy.bytes)}
                    </span>
                  </span>
                  <button type="button" className="button button--small" disabled={busy} onClick={() => void run(() => onBringIn(copy.path))}>
                    {busy ? "Checking and copying…" : "Bring in"}
                  </button>
                </li>
              ))}
            </ul>
          )}
          <button type="button" className="button button--secondary button--small" disabled={busy} onClick={findCopies}>
            Look again
          </button>
        </div>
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
