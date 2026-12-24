import { invoke } from "@tauri-apps/api/core";
import { Gauge } from "lucide-react";
import { useEffect, useState, type FormEvent } from "react";

import { latestReadings, recordReading, type CounterReading } from "../../../api/cashShifts";
import { FormError, Notice, type ErrorView } from "../../../components/Form";
import { formatDateTime } from "../../../utils/format";

interface Props {
  explain: (error: unknown) => ErrorView;
  onClose: () => void;
}

interface PrinterList {
  printers: string[];
  default: string | null;
}

const READING_MAX = 999_999_999_999;

/**
 * T4: type in the page counter the printer shows (its screen or status page),
 * for example when the shop opens and closes. The owner compares how much
 * it went up with the pages PrintFlow sent, to see prints made another way.
 */
export function PrinterCounterPanel({ explain, onClose }: Props) {
  const [printers, setPrinters] = useState<string[]>([]);
  const [latest, setLatest] = useState<CounterReading[]>([]);
  const [printer, setPrinter] = useState("");
  const [reading, setReading] = useState("");
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<ErrorView | null>(null);
  const [saved, setSaved] = useState<string | null>(null);

  useEffect(() => {
    let active = true;
    const fromWindows = invoke<PrinterList>("list_printers").catch(() => null);
    Promise.all([fromWindows, latestReadings()]).then(
      ([list, readings]) => {
        if (!active) return;
        const names = [...new Set([...(list?.printers ?? []), ...readings.map((row) => row.printer_name)])];
        setPrinters(names);
        setLatest(readings);
        setPrinter((current) => current || list?.default || names[0] || "");
      },
      (caught: unknown) => active && setError(explain(caught)),
    );
    return () => {
      active = false;
    };
  }, [explain]);

  const last = latest.find((row) => row.printer_name === printer) ?? null;
  const value = /^\d{1,12}$/.test(reading.trim()) ? Number(reading.trim()) : null;
  const wentDown = last !== null && value !== null && value < last.reading;

  async function submit(event: FormEvent) {
    event.preventDefault();
    if (value === null || value > READING_MAX || !printer.trim()) return;
    setBusy(true);
    setError(null);
    setSaved(null);
    try {
      const row = await recordReading(printer.trim(), value, wentDown ? note : undefined);
      setLatest((rows) => [row, ...rows.filter((other) => other.printer_name !== row.printer_name)]);
      setSaved(`Reading ${row.reading.toLocaleString()} recorded for ${row.printer_name}.`);
      setReading("");
      setNote("");
    } catch (caught) {
      setError(explain(caught));
    } finally {
      setBusy(false);
    }
  }

  return (
    <section className="panel counter-panel" aria-label="Printer counter">
      <div className="cash-shift__head">
        <Gauge aria-hidden="true" size={18} />
        <h2 className="cash-shift__title">Printer counter</h2>
      </div>
      <p className="muted">
        Read the total page count on the printer's screen or status page and type it in, for example when you open and close the shop.
      </p>
      {saved && <Notice>{saved}</Notice>}
      <form className="cash-shift__form" onSubmit={submit} noValidate>
        <div className="field field--short">
          <label htmlFor="counter_printer">Printer</label>
          {printers.length > 0 ? (
            <select id="counter_printer" value={printer} disabled={busy} onChange={(event) => setPrinter(event.target.value)}>
              {printers.map((name) => <option key={name} value={name}>{name}</option>)}
            </select>
          ) : (
            <input
              id="counter_printer"
              value={printer}
              disabled={busy}
              onChange={(event) => setPrinter(event.target.value)}
              maxLength={200}
              autoComplete="off"
            />
          )}
          {last && (
            <p className="field__hint">
              Last reading: {last.reading.toLocaleString()} on {formatDateTime(last.taken_at)}
              {last.taken_by.full_name ? ` by ${last.taken_by.full_name}` : ""}
            </p>
          )}
        </div>
        <div className="field field--short">
          <label htmlFor="counter_reading">Counter now</label>
          <input
            id="counter_reading"
            inputMode="numeric"
            value={reading}
            disabled={busy}
            onChange={(event) => setReading(event.target.value.replace(/[^\d]/g, ""))}
            maxLength={12}
            autoComplete="off"
            placeholder="e.g. 48210"
          />
        </div>
        {wentDown && (
          <div className="field">
            <label htmlFor="counter_note">Why is it lower than last time?</label>
            <input
              id="counter_note"
              value={note}
              disabled={busy}
              onChange={(event) => setNote(event.target.value)}
              maxLength={500}
              autoComplete="off"
              placeholder="e.g. The technician reset the counter"
            />
          </div>
        )}
        <div className="button-row">
          <button
            type="submit"
            className="button"
            disabled={busy || value === null || !printer.trim() || (wentDown && note.trim().length < 3)}
          >
            {busy ? "Saving…" : "Record reading"}
          </button>
          <button type="button" className="button button--secondary" disabled={busy} onClick={onClose}>
            Close
          </button>
        </div>
      </form>
      <FormError error={error} />
    </section>
  );
}
