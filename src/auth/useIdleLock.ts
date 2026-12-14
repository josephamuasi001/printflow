/**
 * Inactivity lock and session heartbeat.
 *
 * - Real input (mouse, keyboard, touch, scroll) counts as activity. The app's
 *   own timers and background requests never do.
 * - While the person is active, a heartbeat tells the backend at most every
 *   30 seconds, which keeps the backend's 15-minute idle timer fresh.
 * - The lock deadline is the EARLIER of: last activity + the backend's idle
 *   limit, and the idle deadline the backend last reported. So the screen
 *   locks no later than the backend would end the session anyway.
 * - At the 12-hour absolute limit the session ends regardless of activity.
 * - One minute before the lock, a warning offers "Stay signed in".
 *
 * The backend enforces both limits on its own (backend/app/auth/sessions.py);
 * this hook only makes the screen follow along promptly.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import { heartbeat, type SessionInfo } from "../api/auth";
import type { LockReason } from "./useAuth";

const ACTIVITY_EVENTS = ["pointerdown", "pointermove", "keydown", "wheel", "touchstart"] as const;
const CHECK_EVERY_MS = 1_000;
const HEARTBEAT_EVERY_MS = 30_000;
const WARN_BEFORE_MS = 60_000;

interface Options {
  session: SessionInfo | null;
  onSession: (session: SessionInfo) => void;
  onLock: (reason: LockReason) => void;
}

/** Returns seconds left before the lock while the warning should show, else null. */
export function useIdleLock({ session, onSession, onLock }: Options): {
  secondsLeft: number | null;
  stayActive: () => void;
} {
  const [secondsLeft, setSecondsLeft] = useState<number | null>(null);
  const lastActivity = useRef(Date.now());
  const lastHeartbeat = useRef(Date.now());
  const heartbeatInFlight = useRef(false);
  const latest = useRef({ session, onSession, onLock });
  latest.current = { session, onSession, onLock };

  const sendHeartbeat = useCallback(() => {
    if (heartbeatInFlight.current) return;
    heartbeatInFlight.current = true;
    lastHeartbeat.current = Date.now();
    heartbeat()
      .then((info) => latest.current.onSession(info))
      .catch(() => {
        // A 401 is handled globally (back to sign-in); other errors are
        // retried on the next activity.
      })
      .finally(() => {
        heartbeatInFlight.current = false;
      });
  }, []);

  const active = session !== null;

  useEffect(() => {
    if (!active) {
      setSecondsLeft(null);
      return;
    }
    lastActivity.current = Date.now();
    lastHeartbeat.current = Date.now();

    const markActive = () => {
      lastActivity.current = Date.now();
    };
    for (const name of ACTIVITY_EVENTS) {
      window.addEventListener(name, markActive, { capture: true, passive: true });
    }

    let locked = false;
    const timer = window.setInterval(() => {
      const current = latest.current.session;
      if (!current || locked) return;
      const now = Date.now();

      if (now >= Date.parse(current.expires_at)) {
        locked = true;
        latest.current.onLock("expired");
        return;
      }
      const deadline = Math.min(
        lastActivity.current + current.idle_timeout_seconds * 1000,
        Date.parse(current.idle_expires_at),
      );
      if (now >= deadline) {
        locked = true;
        latest.current.onLock("idle");
        return;
      }
      if (lastActivity.current > lastHeartbeat.current && now - lastHeartbeat.current >= HEARTBEAT_EVERY_MS) {
        sendHeartbeat();
      }
      const left = deadline - now;
      const next = left <= WARN_BEFORE_MS ? Math.ceil(left / 1000) : null;
      setSecondsLeft((previous) => (previous === next ? previous : next));
    }, CHECK_EVERY_MS);

    return () => {
      window.clearInterval(timer);
      for (const name of ACTIVITY_EVENTS) {
        window.removeEventListener(name, markActive, { capture: true });
      }
    };
  }, [active, sendHeartbeat]);

  const stayActive = useCallback(() => {
    lastActivity.current = Date.now();
    sendHeartbeat();
  }, [sendHeartbeat]);

  return { secondsLeft, stayActive };
}
