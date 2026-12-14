/**
 * Which sign-in screen to show, and the signed-in employee.
 *
 * The screen is a typed value instead of a URL router (approved approach):
 * every possible screen is listed in `Screen`, and TypeScript makes sure
 * each one is handled.
 *
 * React never decides whether someone MAY do something; it only reflects
 * what the backend said. If any request reports that the session ended or a
 * password change is required, this hook switches screens accordingly.
 */

import { useCallback, useEffect, useRef, useState } from "react";

import {
  getMe,
  getSetupStatus,
  logout,
  type Employee,
  type MeResponse,
  type SessionInfo,
  type SetupResponse,
  type SignInResponse,
} from "../api/auth";
import { hasSessionToken, onSessionProblem, setSessionToken } from "../api/client";

export type Screen =
  | { name: "checking" }
  | { name: "unavailable"; message: string }
  | { name: "setup" }
  | { name: "recovery-code"; code: string; context: "setup" | "recovered" }
  | { name: "login"; notice: string | null; username: string }
  | { name: "recover" }
  | { name: "change-password" } // required by the backend before anything else
  | { name: "home" };

export type LockReason = "idle" | "expired";

const NOTICES = {
  sessionEnded: "Your session has ended. Please sign in again.",
  idle: "PrintFlow was locked after 15 minutes without activity. Sign in to continue.",
  expired: "For security, a session lasts at most 12 hours. Please sign in again.",
  signedOut: "You have signed out.",
  recovered: "Access restored. Sign in with your new password.",
} as const;

export interface Auth {
  screen: Screen;
  employee: Employee | null;
  session: SessionInfo | null;
  /** Setup succeeded: keep the session, show the recovery code first. */
  completeSetup: (result: SetupResponse) => void;
  signedIn: (result: SignInResponse) => void;
  /** The person confirmed they wrote the recovery code down. */
  acknowledgeRecoveryCode: () => void;
  recovered: (newCode: string) => void;
  /**
   * Fetch the signed-in employee again (after a password change, or after an
   * admin edits their own account), so name, role and permissions are current.
   */
  refreshMe: () => Promise<void>;
  showLogin: () => void;
  showRecover: () => void;
  signOut: () => Promise<void>;
  lock: (reason: LockReason) => Promise<void>;
  updateSession: (session: SessionInfo) => void;
}

function nextScreenFor(me: MeResponse): Screen {
  return me.employee.must_change_password ? { name: "change-password" } : { name: "home" };
}

export function useAuth(connected: boolean): Auth {
  const [screen, setScreen] = useState<Screen>({ name: "checking" });
  const [employee, setEmployee] = useState<Employee | null>(null);
  const [session, setSession] = useState<SessionInfo | null>(null);
  // The last username, so the sign-in form can be pre-filled after a lock.
  const lastUsername = useRef("");

  const clearSignedIn = useCallback(() => {
    setSessionToken(null);
    setEmployee(null);
    setSession(null);
  }, []);

  const toLogin = useCallback(
    (notice: string | null) => setScreen({ name: "login", notice, username: lastUsername.current }),
    [],
  );

  const applyMe = useCallback((me: MeResponse) => {
    lastUsername.current = me.employee.username;
    setEmployee(me.employee);
    setSession(me.session);
  }, []);

  // Decide the first screen whenever the backend (re)connects.
  useEffect(() => {
    if (!connected) return;
    let cancelled = false;
    (async () => {
      try {
        if (hasSessionToken()) {
          const me = await getMe(); // still signed in? (e.g. after a backend restart)
          if (cancelled) return;
          applyMe(me);
          setScreen(nextScreenFor(me));
          return;
        }
        const status = await getSetupStatus();
        if (cancelled) return;
        if (status.needs_setup) {
          setScreen({ name: "setup" });
        } else {
          toLogin(null);
        }
      } catch (error) {
        if (cancelled) return;
        if (!hasSessionToken()) {
          // Either the session just ended (the listener below handles that)
          // or the backend could not answer.
          const message = error instanceof Error ? error.message : String(error);
          setScreen((current) => (current.name === "login" ? current : { name: "unavailable", message }));
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [connected, applyMe, toLogin]);

  // React to the backend ending the session or requiring a password change.
  useEffect(
    () =>
      onSessionProblem((problem) => {
        if (problem === "session_invalid") {
          clearSignedIn();
          toLogin(NOTICES.sessionEnded);
        } else {
          setScreen({ name: "change-password" });
        }
      }),
    [clearSignedIn, toLogin],
  );

  const signedIn = useCallback(
    (result: SignInResponse) => {
      setSessionToken(result.session_token);
      applyMe(result);
      setScreen(nextScreenFor(result));
    },
    [applyMe],
  );

  const completeSetup = useCallback(
    (result: SetupResponse) => {
      setSessionToken(result.session_token);
      applyMe(result);
      setScreen({ name: "recovery-code", code: result.recovery_code, context: "setup" });
    },
    [applyMe],
  );

  const acknowledgeRecoveryCode = useCallback(() => {
    setScreen((current) => {
      if (current.name !== "recovery-code") return current;
      if (current.context === "recovered") {
        return { name: "login", notice: NOTICES.recovered, username: lastUsername.current };
      }
      return hasSessionToken() ? { name: "home" } : { name: "login", notice: null, username: lastUsername.current };
    });
  }, []);

  const recovered = useCallback((newCode: string) => {
    setScreen({ name: "recovery-code", code: newCode, context: "recovered" });
  }, []);

  const refreshMe = useCallback(async () => {
    try {
      const me = await getMe();
      applyMe(me);
      setScreen(nextScreenFor(me));
    } catch {
      // A session problem is handled by the listener; otherwise stay put.
    }
  }, [applyMe]);

  const endSession = useCallback(
    async (notice: string) => {
      try {
        if (hasSessionToken()) await logout();
      } catch {
        // Already ended on the backend, or the backend is unreachable: the
        // token is dropped below either way, and the backend's own idle and
        // absolute limits end the session.
      }
      clearSignedIn();
      toLogin(notice);
    },
    [clearSignedIn, toLogin],
  );

  const signOut = useCallback(() => endSession(NOTICES.signedOut), [endSession]);
  const lock = useCallback(
    (reason: LockReason) => endSession(reason === "idle" ? NOTICES.idle : NOTICES.expired),
    [endSession],
  );

  return {
    screen,
    employee,
    session,
    completeSetup,
    signedIn,
    acknowledgeRecoveryCode,
    recovered,
    refreshMe,
    showLogin: useCallback(() => toLogin(null), [toLogin]),
    showRecover: useCallback(() => setScreen({ name: "recover" }), []),
    signOut,
    lock,
    updateSession: setSession,
  };
}
