import "./App.css";

import { useCallback, useEffect, useRef, useState } from "react";

import {
  bringInShop,
  createShop,
  listShopCopies,
  listShops,
  openShop,
  rememberShopName,
  removeShopAfterMove,
  takeFirstPageLoad,
  type ShopList,
} from "./api/backend";
import { getShopName } from "./api/shop";

import { useAuth, type Auth } from "./auth/useAuth";
import { useIdleLock } from "./auth/useIdleLock";
import { BackendStatus } from "./components/BackendStatus";
import { ChooseShopScreen } from "./screens/ChooseShopScreen";
import { IdleWarning } from "./components/IdleWarning";
import { DashboardLayout } from "./dashboard/DashboardLayout";
import { useBackendConnection } from "./hooks/useBackendConnection";
import { useBlockReload } from "./hooks/useBlockReload";
import { ChangePasswordScreen } from "./screens/ChangePasswordScreen";
import { LoginScreen } from "./screens/LoginScreen";
import { RecoverScreen } from "./screens/RecoverScreen";
import { RecoveryCodeScreen } from "./screens/RecoveryCodeScreen";
import { SetupScreen } from "./screens/SetupScreen";
import { StartupRecoveryScreen } from "./screens/StartupRecoveryScreen";

/** Every screen except the signed-in dashboard. */
function SignInScreen({ auth, onSwitchShop, severalShops }: { auth: Auth; onSwitchShop: () => void; severalShops: boolean }) {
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
      return <SetupScreen onDone={auth.completeSetup} onSwitchShop={severalShops ? onSwitchShop : undefined} />;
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
          onSwitchShop={onSwitchShop}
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
  useBlockReload();
  const { state, retry } = useBackendConnection();
  const [recoveryMode, setRecoveryMode] = useState(false);
  const connected = state.phase === "connected";
  const auth = useAuth(connected);
  const { secondsLeft, stayActive } = useIdleLock({
    session: connected ? auth.session : null,
    onSession: auth.updateSession,
    onLock: (reason) => void auth.lock(reason),
  });

  // M2: the shops on this PC. With more than one, PrintFlow starts on Choose your shop.
  const [shopList, setShopList] = useState<ShopList | null>(null);
  const [choosing, setChoosing] = useState(false);
  const [chooserNotice, setChooserNotice] = useState<string | null>(null);
  const askedAtStart = useRef(false);
  const refreshShops = useCallback(async () => {
    try {
      const list = await listShops();
      setShopList(list);
      return list;
    } catch {
      return null; // outside the desktop app: one shop, as before
    }
  }, []);
  useEffect(() => {
    void (async () => {
      const list = await refreshShops();
      // Only when PrintFlow has just started, never after a page reload.
      const justStarted = await takeFirstPageLoad().catch(() => true);
      if (list && list.shops.length > 1 && justStarted && !askedAtStart.current) setChoosing(true);
      askedAtStart.current = true;
    })();
  }, [refreshShops]);

  // Remember the open shop's name for the Choose screen (it changes in Settings).
  const screenName = auth.screen.name;
  useEffect(() => {
    if (!connected) return;
    getShopName()
      .then((name) => (name ? rememberShopName(name) : undefined))
      .then(() => refreshShops())
      .catch(() => undefined);
  }, [connected, screenName, refreshShops]);

  const showChooser = useCallback(async () => {
    await refreshShops();
    setChoosing(true);
  }, [refreshShops]);
  const switchShop = useCallback(async () => {
    await auth.signOut();
    setChooserNotice(null);
    await showChooser();
  }, [auth, showChooser]);
  // M3: the copy is made and checked by the backend; the desktop app checks it
  // again with the shop closed and only then removes the shop.
  const movedOff = useCallback(
    async (copyPath: string) => {
      await auth.signOut();
      try {
        await removeShopAfterMove(copyPath);
        setChooserNotice(`The shop was copied to ${copyPath} and removed from this PC.`);
      } catch (error) {
        setChooserNotice(`The shop was not removed: ${error instanceof Error ? error.message : String(error)}`);
      }
      await showChooser();
    },
    [auth, showChooser],
  );
  const severalShops = (shopList?.shops.length ?? 1) > 1;

  const versionLabel = state.phase === "connected" ? `PrintFlow ${state.version} (${state.environment})` : "";
  const idleWarning = connected && secondsLeft !== null && <IdleWarning secondsLeft={secondsLeft} onStay={stayActive} />;

  if (choosing && shopList) {
    return (
      <main className="app">
        <header className="app__header">
          <h1>PrintFlow</h1>
        </header>
        <ChooseShopScreen
          shops={shopList.shops}
          current={shopList.current}
          onOpen={async (shopId) => {
            // The shop that is already open (or still starting) just carries
            // on; restarting it would only add a wait. A failed one restarts.
            if (shopId !== shopList.current || state.phase === "failed") await openShop(shopId);
            setChoosing(false);
          }}
          onCreate={async () => {
            await createShop();
            setChoosing(false);
          }}
          onCancel={connected ? () => setChoosing(false) : undefined}
          notice={chooserNotice}
          onListCopies={listShopCopies}
          onBringIn={async (copyPath) => {
            await bringInShop(copyPath);
            setChooserNotice(null);
            setChoosing(false);
          }}
        />
      </main>
    );
  }

  if (connected && auth.screen.name === "home" && auth.employee) {
    return (
      <>
        <DashboardLayout
          employee={auth.employee}
          session={auth.session}
          versionLabel={versionLabel}
          refreshMe={auth.refreshMe}
          onSignOut={() => void auth.signOut()}
          onSwitchShop={() => void switchShop()}
          onMovedOff={movedOff}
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
        <SignInScreen auth={auth} onSwitchShop={() => void showChooser()} severalShops={severalShops} />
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
