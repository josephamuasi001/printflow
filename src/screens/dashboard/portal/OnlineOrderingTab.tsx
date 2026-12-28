import { Copy, Download, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";

import {
  getOnlineQrSvg,
  getOnlineStatus,
  removeTunnelToken,
  restartTunnel,
  saveOnlineSettings,
  saveTunnelToken,
  TUNNEL_PROBLEMS,
  type OnlineMode,
  type OnlineStatus,
} from "../../../api/online";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { dataUrl, saveFile } from "../../../utils/files";

interface Props {
  /** settings.manage (Owner/Admin): turn it on, test or live, the address and the token. */
  canManage: boolean;
  explain: (error: unknown) => ErrorView;
}

const REFRESH_MS = 5000;

/**
 * W-series: customers order from anywhere through the shop's online
 * address (Cloudflare Tunnel). Test mode gives a temporary address that
 * changes every time PrintFlow starts; live mode uses the shop's own
 * address. The Wi-Fi portal is separate and keeps working without internet.
 */
export function OnlineOrderingTab({ canManage, explain }: Props) {
  const [status, setStatus] = useState<OnlineStatus | null>(null);
  const [qr, setQr] = useState<{ svg: Blob; image: string; url: string } | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  // What is ticked in Settings now (saved or not): Live shows the token box at once.
  const [pickedMode, setPickedMode] = useState<OnlineMode | null>(null);
  const qrFor = useRef<string | null>(null); // the link the QR code shows (fetched again only when it changes)

  const show = useCallback(
    async (next: OnlineStatus) => {
      setStatus(next);
      if (!next.url) {
        qrFor.current = null;
        setQr(null);
        return;
      }
      if (qrFor.current === next.url) return;
      qrFor.current = next.url;
      try {
        const svg = await getOnlineQrSvg();
        setQr({ svg, image: await dataUrl(svg), url: next.url });
      } catch (caught) {
        qrFor.current = null;
        setError(explain(caught));
      }
    },
    [explain],
  );

  useEffect(() => {
    let stopped = false;
    const load = () =>
      getOnlineStatus().then(
        (next) => {
          if (!stopped) void show(next);
        },
        (caught: unknown) => {
          if (!stopped) setError(explain(caught));
        },
      );
    void load();
    const timer = window.setInterval(() => void load(), REFRESH_MS);
    return () => {
      stopped = true;
      window.clearInterval(timer);
    };
  }, [show, explain]);

  if (!status) {
    return (
      <section className="panel">
        <FormError error={error} />
        {!error && <p className="muted">Loading online ordering…</p>}
      </section>
    );
  }

  const saved = async (next: OnlineStatus, text: string) => {
    setError(null);
    setMessage(text);
    await show(next);
  };

  return (
    <>
      <section className="panel">
        <h2>Status</h2>
        <StatusLine status={status} />
        {status.enabled && status.tunnel_problem && (
          <p className="warning">{TUNNEL_PROBLEMS[status.tunnel_problem] ?? status.tunnel_problem}</p>
        )}
        {status.enabled && status.mode === "test" && (
          <p className="muted">
            Test mode: the address below is temporary. It changes every time PrintFlow or the PC restarts, so use it
            only to try online ordering, never on flyers.
          </p>
        )}
        <p className="muted">
          Online orders are printed and paid like Wi-Fi and phone orders: by cash at the counter or by MoMo. The Wi-Fi
          QR code keeps working without internet.
        </p>
        {canManage && status.enabled && (
          <RestartButton explain={explain} onDone={(next) => saved(next, "The tunnel is starting again.")} />
        )}
        {message && <Notice>{message}</Notice>}
        <FormError error={error} />
      </section>

      <section className="panel">
        <h2>Link and QR code for customers</h2>
        {!status.url && <p className="muted">{status.enabled ? "Waiting for the tunnel to connect…" : "Online ordering is off."}</p>}
        {status.url && (
          <>
            {qr && <img className="qr-code" src={qr.image} alt="QR code for online ordering" />}
            <p>
              Link: <code className="portal-url">{status.url}</code>
            </p>
            <div className="button-row">
              <CopyButton text={status.url} />
              {qr && (
                <button type="button" className="button button--secondary button--icon" onClick={() => saveFile(qr.svg, "printflow-online-qr.svg")}>
                  <Download aria-hidden="true" size={16} />
                  Save QR code (SVG)
                </button>
              )}
            </div>
          </>
        )}
      </section>

      {canManage && (
        <SettingsForm
          key={`${status.enabled}-${status.mode}-${status.hostname}-${status.port}`}
          status={status}
          explain={explain}
          onSaved={saved}
          onModeChange={setPickedMode}
        />
      )}
      {canManage && (pickedMode ?? status.mode) === "live" && <TokenForm status={status} explain={explain} onSaved={saved} />}
      {canManage && (
        <section className="panel">
          <LiveGuide port={status.port} />
        </section>
      )}
    </>
  );
}

function StatusLine({ status }: { status: OnlineStatus }) {
  const ok = status.enabled && status.listening && status.tunnel_state === "connected";
  const dot = ok ? "status-dot status-dot--ok" : status.enabled ? "status-dot status-dot--error" : "status-dot";
  let text: string;
  if (!status.enabled) text = "Turned off. Customers can only order on the shop's Wi-Fi.";
  else if (!status.listening && status.listen_error === "cannot_listen")
    text = `Turned on, but port ${status.port} is already in use on this PC (perhaps by PrintFlow for another shop, or another program). Choose another port under Settings below, for example ${status.port === 65535 ? 8382 : status.port + 1}.`;
  else if (!status.listening) text = "Turned on, but the online portal is not running. Try saving again or restart PrintFlow.";
  else if (status.tunnel_state === "connected") text = "Connected. Customers anywhere can order with the link below.";
  else if (status.tunnel_state === "starting") text = "Connecting to Cloudflare…";
  else if (status.tunnel_state === "retrying") text = "Not connected. Trying again…";
  else text = "Not connected.";
  return (
    <p className="status-row status-row--start">
      <span className={dot} aria-hidden="true" />
      {text}
    </p>
  );
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  async function copy() {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 2000);
    } catch {
      setCopied(false);
    }
  }
  return (
    <button type="button" className="button button--secondary button--icon" onClick={() => void copy()}>
      <Copy aria-hidden="true" size={16} />
      {copied ? "Copied" : "Copy link"}
    </button>
  );
}

function RestartButton({ explain, onDone }: { explain: (error: unknown) => ErrorView; onDone: (next: OnlineStatus) => Promise<void> }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  async function restart() {
    setBusy(true);
    setError(null);
    try {
      await onDone(await restartTunnel());
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <button type="button" className="button button--secondary button--icon" disabled={busy} onClick={() => void restart()}>
        <RefreshCw aria-hidden="true" size={16} />
        {busy ? "Restarting…" : "Restart the tunnel"}
      </button>
      <FormError error={error} />
    </>
  );
}

function SettingsForm({
  status,
  explain,
  onSaved,
  onModeChange,
}: {
  status: OnlineStatus;
  explain: (error: unknown) => ErrorView;
  onSaved: (next: OnlineStatus, message: string) => Promise<void>;
  onModeChange: (mode: OnlineMode) => void;
}) {
  const [enabled, setEnabled] = useState(status.enabled);
  const [mode, setMode] = useState<OnlineMode>(status.mode);
  useEffect(() => onModeChange(mode), [mode, onModeChange]);
  const [hostname, setHostname] = useState(status.hostname ?? "");
  const [port, setPort] = useState(String(status.port));
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    const portNumber = Number(port.trim());
    if (!/^\d{4,5}$/.test(port.trim()) || portNumber < 1024 || portNumber > 65535) {
      setError({ message: "The port must be a number from 1024 to 65535.", items: [] });
      return;
    }
    setBusy(true);
    setError(null);
    try {
      const next = await saveOnlineSettings({ enabled, mode, hostname: hostname.trim() || null, port: portNumber });
      await onSaved(next, enabled ? "Saved. The tunnel is connecting; this takes a few seconds." : "Saved. Online ordering is off.");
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
        Online ordering on (customers anywhere can send files and order)
      </label>
      <fieldset className="choice-group choice-group--stack">
        <legend>Address</legend>
        <label className="checkbox choice-option">
          <input type="radio" name="online-mode" checked={mode === "test"} onChange={() => setMode("test")} />
          <span>
            <strong>Test</strong>
            <span className="choice-option__hint">
              A temporary address from Cloudflare: free, no account, changes on every start.
            </span>
          </span>
        </label>
        <label className="checkbox choice-option">
          <input type="radio" name="online-mode" checked={mode === "live"} onChange={() => setMode("live")} />
          <span>
            <strong>Live</strong>
            <span className="choice-option__hint">
              The shop's own address. Needs a domain on Cloudflare and a tunnel token.
            </span>
          </span>
        </label>
      </fieldset>
      {mode === "live" && (
        <div className="field">
          <label htmlFor="online-hostname">The shop's online address</label>
          <input
            id="online-hostname"
            value={hostname}
            maxLength={253}
            placeholder="order.myshop.com"
            autoComplete="off"
            onChange={(event) => setHostname(event.target.value)}
          />
          <p className="field__hint">The public hostname you set for the tunnel in Cloudflare, without https://.</p>
        </div>
      )}
      <div className="field field--short">
        <label htmlFor="online-port">Port on this PC</label>
        <input
          id="online-port"
          value={port}
          inputMode="numeric"
          maxLength={5}
          autoComplete="off"
          onChange={(event) => setPort(event.target.value)}
        />
        <p className="field__hint">
          Leave it as it is ({status.port === 8381 ? "8381 is the usual one" : "the usual one is 8381"}). Change it only if
          another shop on this PC is online too, or another program uses it: each shop needs its own port. In Live mode,
          change it in Cloudflare's public hostname too (service URL 127.0.0.1:port).
        </p>
      </div>
      <FormError error={error} />
      <button type="submit" className="button" disabled={busy}>
        {busy ? "Saving…" : "Save"}
      </button>
    </form>
  );
}

function TokenForm({
  status,
  explain,
  onSaved,
}: {
  status: OnlineStatus;
  explain: (error: unknown) => ErrorView;
  onSaved: (next: OnlineStatus, message: string) => Promise<void>;
}) {
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);

  async function submit(event: FormEvent) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const next = await saveTunnelToken(token);
      setToken("");
      await onSaved(next, "The token is saved (encrypted on this PC). The tunnel is connecting.");
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  async function remove() {
    setBusy(true);
    setError(null);
    try {
      await onSaved(await removeTunnelToken(), "The token is removed. Live online ordering stops until a new one is pasted.");
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <form className="panel" onSubmit={submit} noValidate>
      <h2>Tunnel token</h2>
      <p className="muted">
        {status.has_token
          ? "A token is saved (encrypted; it is never shown again). Paste a new one only if you made a new tunnel."
          : "No token saved yet."}
      </p>
      <div className="field">
        <label htmlFor="online-token">Token or install command from Cloudflare</label>
        <input
          id="online-token"
          type="password"
          value={token}
          autoComplete="off"
          spellCheck={false}
          maxLength={8000}
          onChange={(event) => setToken(event.target.value)}
        />
        <p className="field__hint">You can paste the whole "cloudflared.exe service install …" command: only the token is kept.</p>
      </div>
      <FormError error={error} />
      <div className="button-row">
        <button type="submit" className="button" disabled={busy || token.trim() === ""}>
          {busy ? "Saving…" : "Save token"}
        </button>
        {status.has_token && (
          <button type="button" className="button button--secondary" disabled={busy} onClick={() => void remove()}>
            Remove token
          </button>
        )}
      </div>
    </form>
  );
}

function LiveGuide({ port }: { port: number }) {
  return (
    <details className="fixed-address-guide">
      <summary>How to go live with the shop's own address (once)</summary>
      <ol>
        <li>
          Get a domain name (for example <code>myshop.com</code>) and add it to a free Cloudflare account at
          dash.cloudflare.com.
        </li>
        <li>
          In Cloudflare, open <strong>Zero Trust → Networks → Tunnels</strong> and choose <strong>Create a tunnel</strong>{" "}
          (type Cloudflared). Give it a name, e.g. the shop's name.
        </li>
        <li>
          Cloudflare shows an install command for Windows. <strong>Do not run it.</strong> Copy it, tick{" "}
          <strong>Live</strong> above and paste it into the <strong>Tunnel token</strong> box that appears, then press Save
          token: PrintFlow runs the tunnel itself.
        </li>
        <li>
          Add a <strong>public hostname</strong>, e.g. <code>order</code> . <code>myshop.com</code>, with service type{" "}
          <strong>HTTP</strong> and URL <code>127.0.0.1:{port}</code>.
        </li>
        <li>Choose Live above, type that address (order.myshop.com) and save. The status turns green when it is connected.</li>
      </ol>
    </details>
  );
}
