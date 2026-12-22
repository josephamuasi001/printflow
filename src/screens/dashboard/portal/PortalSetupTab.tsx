import { Download, KeyRound } from "lucide-react";
import { useCallback, useEffect, useState, type FormEvent } from "react";

import {
  DEFAULT_PORT,
  getPortalStatus,
  getQrSvg,
  LISTEN_ERRORS,
  newAccessKey,
  savePortalSettings,
  type PortalStatus,
} from "../../../api/portal";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { dataUrl, saveFile } from "../../../utils/files";

interface Props {
  /** portal.manage: change the settings and the access key. */
  canManage: boolean;
  explain: (error: unknown) => ErrorView;
}

/**
 * Where the portal listens, whether it runs, and its QR code.
 *
 * The QR code holds the PC's address on the shop's Wi-Fi and the access key.
 * Before printing it, give the PC a fixed address in the router (otherwise
 * the address can change and the printed code stops working).
 */
export function PortalSetupTab({ canManage, explain }: Props) {
  const [status, setStatus] = useState<PortalStatus | null>(null);
  const [qr, setQr] = useState<{ svg: Blob; image: string } | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);

  const show = useCallback(
    async (next: PortalStatus) => {
      setStatus(next);
      if (!next.url) {
        setQr(null);
        return;
      }
      try {
        const svg = await getQrSvg();
        setQr({ svg, image: await dataUrl(svg) });
      } catch (caught) {
        setError(explain(caught));
      }
    },
    [explain],
  );

  useEffect(() => {
    getPortalStatus().then(show, (caught: unknown) => setError(explain(caught)));
  }, [show, explain]);

  if (!status) {
    return (
      <section className="panel">
        <FormError error={error} />
        {!error && <p className="muted">Loading the portal's status…</p>}
      </section>
    );
  }

  return (
    <>
      <section className="panel">
        <h2>Status</h2>
        <p className="status-row status-row--start">
          <span className={status.running ? "status-dot status-dot--ok" : status.enabled ? "status-dot status-dot--error" : "status-dot"} aria-hidden="true" />
          {status.running
            ? `Running on ${status.listening_host ?? status.host}:${status.port}. Customers on the shop's Wi-Fi can use it.`
            : status.enabled
              ? "Turned on, but not running."
              : "Turned off. Customers cannot upload."}
        </p>
        {status.enabled && !status.running && status.error && (
          <p className="warning">{LISTEN_ERRORS[status.error] ?? status.error}</p>
        )}
        {status.network_public && (
          <div className="qr-outdated" role="alert">
            <p>
              <strong>Phones may not be able to open the customer page.</strong> Windows treats this Wi-Fi
              {status.network_name ? ` ("${status.network_name}")` : ""} as a <strong>Public</strong> network, and on Public
              networks Windows Firewall usually blocks other devices.
            </p>
            <p>
              Fix it once in Windows: <strong>Settings → Network &amp; internet → Wi-Fi →</strong>{" "}
              {status.network_name ?? "this network"} <strong>→ Network profile type: Private</strong>. Then scan the QR code
              again. (Only do this on the shop's own Wi-Fi, never on a café's.)
            </p>
          </div>
        )}
        {status.qr_outdated && status.listening_host && (
          <div className="qr-outdated" role="alert">
            <p>
              <strong>The printed QR code no longer works.</strong> The router gave this PC a new address (
              {status.listening_host} instead of {status.host}). The portal moved with it, so customers can still order if they scan the new code
              below. Print it and replace the old one, or give this PC a fixed address in the router (see below).
            </p>
            {canManage && (
              <UseNewAddressButton
                status={status}
                explain={explain}
                onSaved={async (next) => {
                  setError(null);
                  setMessage("The new address is saved. Print the QR code below and put it up in place of the old one.");
                  await show(next);
                }}
              />
            )}
          </div>
        )}
        {status.enabled && (
          <p className="status-row status-row--start">
            <span className={status.ordering_available ? "status-dot status-dot--ok" : "status-dot status-dot--error"} aria-hidden="true" />
            {status.ordering_available
              ? "Customers can order from their phones."
              : `Ordering from phones is not set up: ${status.ordering_problem ?? "ask the Owner/Admin."}`}
          </p>
        )}
        {message && <Notice>{message}</Notice>}
        <FormError error={error} />
      </section>

      {canManage && (
        <SettingsForm
          key={`${status.enabled}-${status.host}-${status.port}`}
          status={status}
          explain={explain}
          onSaved={async (next, text) => {
            setError(null);
            setMessage(text);
            await show(next);
          }}
        />
      )}

      <section className="panel">
        <h2>QR code for the counter</h2>
        {!status.url && <p className="muted">Choose the portal's address first.</p>}
        {status.url && (
          <>
            {qr && <img className="qr-code" src={qr.image} alt="QR code for the upload page" />}
            <p>
              Address: <code className="portal-url">{status.url}</code>
            </p>
            <p className="muted">
              Customers must be on the shop's Wi-Fi. Before printing the code, give this PC a fixed address in the
              router (a "DHCP reservation"); if the address changes, printed codes stop working.
            </p>
            <FixedAddressGuide address={status.listening_host ?? status.host} />
            <div className="button-row">
              {qr && (
                <button type="button" className="button button--secondary button--icon" onClick={() => saveFile(qr.svg, "printflow-portal-qr.svg")}>
                  <Download aria-hidden="true" size={16} />
                  Save QR code (SVG)
                </button>
              )}
              {canManage && (
                <NewKeyButton
                  explain={explain}
                  onChanged={async (next) => {
                    setMessage("New access key made. Old QR codes and addresses no longer open the upload page.");
                    await show(next);
                  }}
                />
              )}
            </div>
          </>
        )}
      </section>
    </>
  );
}

function SettingsForm({
  status,
  explain,
  onSaved,
}: {
  status: PortalStatus;
  explain: (error: unknown) => ErrorView;
  onSaved: (next: PortalStatus, message: string) => Promise<void>;
}) {
  const [enabled, setEnabled] = useState(status.enabled);
  const [host, setHost] = useState(status.host ?? status.addresses[0] ?? "");
  const [port, setPort] = useState(String(status.port || DEFAULT_PORT));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const choices = status.host && !status.addresses.includes(status.host) ? [status.host, ...status.addresses] : status.addresses;

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const next = await savePortalSettings({ enabled, host: host || null, port: Number.parseInt(port, 10) || 0 });
      await onSaved(next, next.running ? "Saved. The portal is running." : enabled ? "Saved, but the portal is not running." : "Saved. The portal is off.");
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="panel" onSubmit={submit} noValidate>
      <h2>Settings</h2>
      <label className="checkbox">
        <input type="checkbox" checked={enabled} onChange={(event) => setEnabled(event.target.checked)} />
        Portal on (customers on the shop's Wi-Fi can send files)
      </label>
      <div className="form-grid">
        <div className="field">
          <label htmlFor="portal-host">This PC's address on the shop's Wi-Fi</label>
          <select id="portal-host" value={host} onChange={(event) => setHost(event.target.value)}>
            {choices.length === 0 && <option value="">No network found</option>}
            {choices.map((address) => (
              <option key={address} value={address}>
                {address}
                {status.addresses.includes(address) ? "" : " (not found now)"}
              </option>
            ))}
          </select>
          <p className="field__hint">Only this address is used; the portal is never reachable from other networks.</p>
        </div>
        <div className="field field--short">
          <label htmlFor="portal-port">Port</label>
          <input id="portal-port" inputMode="numeric" value={port} onChange={(event) => setPort(event.target.value)} />
        </div>
      </div>
      <p className="muted">
        The first time the portal starts, Windows may ask whether PrintFlow may accept connections on private networks:
        choose Allow.
      </p>
      <FormError error={error} />
      <button type="submit" className="button" disabled={busy}>
        {busy ? "Saving…" : "Save"}
      </button>
    </form>
  );
}

function NewKeyButton({ explain, onChanged }: { explain: (error: unknown) => ErrorView; onChanged: (next: PortalStatus) => Promise<void> }) {
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);

  if (!confirming) {
    return (
      <button type="button" className="button button--secondary button--icon" onClick={() => setConfirming(true)}>
        <KeyRound aria-hidden="true" size={16} />
        New access key…
      </button>
    );
  }

  async function confirm() {
    setBusy(true);
    try {
      const next = await newAccessKey();
      setConfirming(false);
      await onChanged(next);
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="confirm" role="alertdialog" aria-labelledby="new-key-title">
      <p id="new-key-title">
        Make a new access key? <strong>Every printed QR code stops working</strong> and must be replaced. Customers'
        tracking links keep working.
      </p>
      <FormError error={error} />
      <div className="button-row">
        <button type="button" className="button button--danger" disabled={busy} onClick={() => void confirm()}>
          {busy ? "Changing…" : "Yes, new key"}
        </button>
        <button type="button" className="button button--secondary" disabled={busy} onClick={() => setConfirming(false)}>
          Cancel
        </button>
      </div>
    </div>
  );
}

/** P4: save the address the portal moved to, so the QR code to print is the right one from now on. */
function UseNewAddressButton({
  status,
  explain,
  onSaved,
}: {
  status: PortalStatus;
  explain: (error: unknown) => ErrorView;
  onSaved: (next: PortalStatus) => Promise<void>;
}) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  async function save() {
    setBusy(true);
    setError(null);
    try {
      await onSaved(await savePortalSettings({ enabled: status.enabled, host: status.listening_host, port: status.port }));
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <button type="button" className="button" disabled={busy} onClick={() => void save()}>
        {busy ? "Saving…" : `Use ${status.listening_host} from now on`}
      </button>
      <FormError error={error} />
    </>
  );
}

/** P4: how to keep the same QR code for good: a fixed address in the router. */
function FixedAddressGuide({ address }: { address: string | null }) {
  return (
    <details className="fixed-address-guide">
      <summary>How to keep the same QR code for good (5 minutes, once)</summary>
      <ol>
        <li>
          On this PC, open a browser and go to the router's page. It is printed on a sticker under the router, usually{" "}
          <code>192.168.1.1</code> or <code>192.168.0.1</code>. Sign in with the password on the same sticker.
        </li>
        <li>
          Find <strong>DHCP</strong>, <strong>LAN</strong> or <strong>Address reservation</strong> (the name differs
          between routers; on some it is under Advanced).
        </li>
        <li>
          Choose <strong>Add reservation</strong>, pick this PC from the list of connected devices, and give it the address{" "}
          <code>{address ?? "shown above"}</code>.
        </li>
        <li>Save. From now on this PC always gets the same address, so the printed QR code keeps working.</li>
        <li>
          If the router asks for a "MAC address", Windows shows it in Settings → Network &amp; internet → Wi-Fi → this
          network → Properties ("Physical address").
        </li>
      </ol>
      <p className="muted">
        You only need to print a new code if you change the router, or if you make a new access key on purpose.
      </p>
    </details>
  );
}
