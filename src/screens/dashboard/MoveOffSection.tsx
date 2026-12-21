import { useEffect, useState, type FormEvent } from "react";

import { getMoveOffDestinations, makeMoveOffCopy, type MoveOffDestination } from "../../api/shop";
import { describeError, Field, FormError, type ErrorView } from "../../components/Form";

interface Props {
  shopName: string | null;
  /** The checked copy is made: the app signs out, checks it again and removes the shop. */
  onMovedOff: (copyPath: string) => Promise<void>;
}

/**
 * M3: Settings -> Move this shop off this PC (Owner/Admin). PrintFlow makes a
 * full copy on the Desktop or a USB drive and checks it; only then, after a
 * second check with the shop closed, does the desktop app remove the shop.
 */
export function MoveOffSection({ shopName, onMovedOff }: Props) {
  const [open, setOpen] = useState(false);
  const [places, setPlaces] = useState<MoveOffDestination[] | null>(null);
  const [destination, setDestination] = useState("");
  const [password, setPassword] = useState("");
  const [typedName, setTypedName] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);

  async function loadPlaces() {
    setError(null);
    try {
      const found = await getMoveOffDestinations();
      setPlaces(found);
      setDestination((current) => (found.some((place) => place.id === current) ? current : (found[0]?.id ?? "")));
    } catch (caught) {
      setError(describeError(caught));
    }
  }

  useEffect(() => {
    if (open) void loadPlaces();
  }, [open]);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const copy = await makeMoveOffCopy({ destination, password, confirm_name: typedName });
      setPassword("");
      await onMovedOff(copy.copy_path);
    } catch (caught) {
      setError(describeError(caught));
      setPassword("");
      setBusy(false);
    }
  }

  return (
    <div className="move-off">
      <h3>Move this shop off this PC</h3>
      <p className="muted">
        For when this PC goes to another shop. PrintFlow copies everything (orders, customers, prices, files and
        backups) to the Desktop or a USB drive and checks the copy. Only then is this shop removed from this PC. The copy
        can be brought in on another PC with PrintFlow.
      </p>
      {!open ? (
        <button type="button" className="button button--secondary" onClick={() => setOpen(true)}>
          Move this shop off this PC…
        </button>
      ) : !shopName ? (
        <p className="muted">Save the shop's name above first.</p>
      ) : (
        <form onSubmit={submit} noValidate className="move-off__form">
          <div className="field">
            <label htmlFor="move-off-place">Save the copy to</label>
            <div className="move-off__place">
              <select id="move-off-place" value={destination} onChange={(event) => setDestination(event.target.value)} disabled={busy || !places?.length}>
                {(places ?? []).map((place) => (
                  <option key={place.id} value={place.id}>
                    {place.label}
                  </option>
                ))}
              </select>
              <button type="button" className="button button--secondary button--small" disabled={busy} onClick={() => void loadPlaces()}>
                Look again
              </button>
            </div>
            <p className="field__hint">Plug a USB drive in and press Look again to see it here.</p>
          </div>
          <Field id="move-off-password" label="Your password" type="password" value={password} onChange={setPassword} autoComplete="current-password" />
          <Field
            id="move-off-name"
            label={`Type the shop's name to confirm: ${shopName}`}
            value={typedName}
            onChange={setTypedName}
            autoComplete="off"
            maxLength={100}
          />
          <FormError error={error} />
          <p className="move-off__warning" role="note">
            After the copy is checked, this shop's data is removed from this PC and everyone is signed out.
          </p>
          <div className="button-row">
            <button type="submit" className="button button--danger" disabled={busy || !destination || !password || !typedName.trim()}>
              {busy ? "Copying and checking… this can take a few minutes" : "Copy, check and remove this shop"}
            </button>
            <button type="button" className="button button--secondary" disabled={busy} onClick={() => setOpen(false)}>
              Cancel
            </button>
          </div>
        </form>
      )}
      {!open && <FormError error={error} />}
    </div>
  );
}
