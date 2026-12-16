import "./App.css";

import { useState } from "react";

import { useAuth, type Auth } from "./auth/useAuth";
import { useIdleLock } from "./auth/useIdleLock";
import { BackendStatus } from "./components/BackendStatus";
import { IdleWarning } from "./components/IdleWarning";
import { DashboardLayout } from "./dashboard/DashboardLayout";
import { useBackendConnection } from "./hooks/useBackendConnection";
import { ChangePasswordScreen } from "./screens/ChangePasswordScreen";
import { LoginScreen } from "./screens/LoginScreen";
import { RecoverScreen } from "./screens/RecoverScreen";
import { RecoveryCodeScreen } from "./screens/RecoveryCodeScreen";
import { SetupScreen } from "./screens/SetupScreen";
import { StartupRecoveryScreen } from "./screens/StartupRecoveryScreen";

/** Every screen except the signed-in dashboard. */
function SignInScreen({ auth }: { auth: Auth }) {
  const { screen } = auth;
  switch (screen.name) {
    case "checking":
      return (
        <p className="muted" role="status">
          Loading…
        </p>
      );
    case "unavailable":
      return (
        <div className="form-error" role="alert">
          <p>PrintFlow could not check the sign-in status: {screen.message}</p>
        </div>
      );
    case "setup":
      return <SetupScreen onDone={auth.completeSetup} />;
    case "recovery-code":
      return <RecoveryCodeScreen code={screen.code} context={screen.context} onContinue={auth.acknowledgeRecoveryCode} />;
    case "login":
      return (
        <LoginScreen
          // A new key resets the form whenever the notice changes (e.g. after a lock).
          key={`${screen.notice}-${screen.username}`}
          notice={screen.notice}
          initialUsername={screen.username}
          onSignedIn={auth.signedIn}
          onForgot={auth.showRecover}
        />
      );
    case "recover":
      return <RecoverScreen onRecovered={auth.recovered} onBack={auth.showLogin} />;
    case "change-password":
      return <ChangePasswordScreen onChanged={() => void auth.refreshMe()} onSignOut={() => void auth.signOut()} />;
    case "home":
      return null; // rendered by App as the dashboard
  }
}

function App() {
  const { state, retry } = useBackendConnection();
  const [recoveryMode, setRecoveryMode] = useState(false);
  const connected = state.phase === "connected";
  const auth = useAuth(connected);
  const { secondsLeft, stayActive } = useIdleLock({
    session: connected ? auth.session : null,
    onSession: auth.updateSession,
    onLock: (reason) => void auth.lock(reason),
  });

  const versionLabel = state.phase === "connected" ? `PrintFlow ${state.version} (${state.environment})` : "";
  const idleWarning = connected && secondsLeft !== null && <IdleWarning secondsLeft={secondsLeft} onStay={stayActive} />;

  if (connected && auth.screen.name === "home" && auth.employee) {
    return (
      <>
        <DashboardLayout
          employee={auth.employee}
          session={auth.session}
          versionLabel={versionLabel}
          refreshMe={auth.refreshMe}
          onSignOut={() => void auth.signOut()}
        />
        {idleWarning}
      </>
    );
  }

  return (
    <main className="app">
      <header className="app__header">
        <h1>PrintFlow</h1>
      </header>
      {connected ? (
        <SignInScreen auth={auth} />
      ) : state.phase === "failed" && recoveryMode ? (
        <StartupRecoveryScreen
          reason={state.reason}
          onRetry={retry}
          onBack={() => setRecoveryMode(false)}
        />
      ) : (
        <BackendStatus state={state} onRetry={retry} onRecover={() => setRecoveryMode(true)} />
      )}
      {idleWarning}
      {connected && <footer className="app__footer">{versionLabel}</footer>}
    </main>
  );
}

export default App;
