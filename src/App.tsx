import "./App.css";

import { useAuth, type Auth } from "./auth/useAuth";
import { useIdleLock } from "./auth/useIdleLock";
import { BackendStatus } from "./components/BackendStatus";
import { IdleWarning } from "./components/IdleWarning";
import { useBackendConnection } from "./hooks/useBackendConnection";
import { ChangePasswordScreen } from "./screens/ChangePasswordScreen";
import { HomeScreen } from "./screens/HomeScreen";
import { LoginScreen } from "./screens/LoginScreen";
import { RecoverScreen } from "./screens/RecoverScreen";
import { RecoveryCodeScreen } from "./screens/RecoveryCodeScreen";
import { SetupScreen } from "./screens/SetupScreen";

function CurrentScreen({ auth }: { auth: Auth }) {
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
      return (
        <ChangePasswordScreen
          forced={screen.forced}
          onChanged={() => void auth.passwordChanged()}
          onCancel={() => void auth.passwordChanged()}
          onSignOut={() => void auth.signOut()}
        />
      );
    case "home":
      return auth.employee ? (
        <HomeScreen employee={auth.employee} onChangePassword={auth.showChangePassword} onSignOut={() => void auth.signOut()} />
      ) : null;
  }
}

function App() {
  const { state, retry } = useBackendConnection();
  const connected = state.phase === "connected";
  const auth = useAuth(connected);
  const { secondsLeft, stayActive } = useIdleLock({
    session: connected ? auth.session : null,
    onSession: auth.updateSession,
    onLock: (reason) => void auth.lock(reason),
  });

  return (
    <main className="app">
      <header className="app__header">
        <h1>PrintFlow</h1>
      </header>
      {connected ? <CurrentScreen auth={auth} /> : <BackendStatus state={state} onRetry={retry} />}
      {connected && secondsLeft !== null && <IdleWarning secondsLeft={secondsLeft} onStay={stayActive} />}
      {state.phase === "connected" && (
        <footer className="app__footer">
          PrintFlow {state.version} ({state.environment})
        </footer>
      )}
    </main>
  );
}

export default App;
