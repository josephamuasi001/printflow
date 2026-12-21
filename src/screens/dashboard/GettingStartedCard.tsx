import { ArrowRight, CheckCircle2, Circle } from "lucide-react";
import { useEffect, useState } from "react";

import { getGettingStarted, setGettingStartedHidden, type GettingStarted, type GettingStartedKey } from "../../api/shop";
import { describeError, FormError, type ErrorView } from "../../components/Form";
import type { SectionId } from "../../dashboard/sections";

interface StepText {
  title: string;
  todo: string;
  done: string;
  section: SectionId;
  action: string;
}

const STEPS: Record<GettingStartedKey, StepText> = {
  shop: {
    title: "Add your shop's details",
    todo: "Your shop's name goes on receipts, the sign-in screen and the page customers use to send files.",
    done: "Your shop's name and contacts are saved.",
    section: "settings",
    action: "Shop details",
  },
  prices: {
    title: "Set and publish your prices",
    todo: "Orders can be priced only from a published price list. Enter your own prices, then publish them.",
    done: "Your price list is published.",
    section: "pricing",
    action: "Pricing",
  },
  momo: {
    title: "Add your Mobile Money number",
    todo: "With the number and account name, customers can choose to pay by MoMo.",
    done: "Customers can pay by MoMo.",
    section: "settings",
    action: "Shop details",
  },
  staff: {
    title: "Add your staff",
    todo: "Give each cashier and print operator their own account, so the audit log shows who did what.",
    done: "Your staff have their own accounts.",
    section: "employees",
    action: "Employees",
  },
  portal: {
    title: "Let customers order from their phones",
    todo: "Turn on the customer portal and print the QR code for your counter.",
    done: "Customers can send files from their phones.",
    section: "portal",
    action: "Customer portal",
  },
};

/**
 * S4: the Owner/Admin's getting-started list at the top of the dashboard,
 * until every step is done or they hide it. The ticks come from the backend,
 * worked out from the shop's real data; nothing is ticked by hand.
 */
export function GettingStartedCard({ onOpen }: { onOpen: (id: SectionId) => void }) {
  const [status, setStatus] = useState<GettingStarted | null>(null);
  const [error, setError] = useState<ErrorView | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let active = true;
    getGettingStarted()
      .then((next) => active && setStatus(next))
      .catch(() => undefined); // a convenience: the dashboard works without it
    return () => {
      active = false;
    };
  }, []);

  if (!status || status.hidden || status.complete) return null;

  async function hide() {
    setBusy(true);
    setError(null);
    try {
      setStatus(await setGettingStartedHidden(true));
    } catch (caught) {
      setError(describeError(caught));
      setBusy(false);
    }
  }

  const done = status.steps.filter((step) => step.done).length;
  return (
    <section className="panel getting-started" aria-labelledby="getting-started-title">
      <div className="getting-started__head">
        <div>
          <h2 id="getting-started-title">Get your shop ready</h2>
          <p className="muted">
            {done} of {status.steps.length} done. Only you see this list.
          </p>
        </div>
        <button type="button" className="button button--secondary button--small" disabled={busy} onClick={() => void hide()}>
          Hide this list
        </button>
      </div>
      <ol className="getting-started__steps">
        {status.steps.map((step) => {
          const text = STEPS[step.key];
          const todo = step.key === "prices" && status.prices_drafted ? "Your draft price list is started. Finish your prices, then publish them." : text.todo;
          return (
            <li key={step.key} className={step.done ? "getting-started__step getting-started__step--done" : "getting-started__step"}>
              {step.done ? (
                <CheckCircle2 size={20} aria-label="Done" className="getting-started__icon getting-started__icon--done" />
              ) : (
                <Circle size={20} aria-label="Not done yet" className="getting-started__icon" />
              )}
              <div className="getting-started__text">
                <strong>
                  {text.title}
                  {step.optional && <span className="muted"> (optional)</span>}
                </strong>
                <span className="muted">{step.done ? text.done : todo}</span>
              </div>
              {!step.done && (
                <button type="button" className="button button--secondary button--small" onClick={() => onOpen(text.section)}>
                  {text.action}
                  <ArrowRight size={15} aria-hidden="true" />
                </button>
              )}
            </li>
          );
        })}
      </ol>
      <FormError error={error} />
    </section>
  );
}
