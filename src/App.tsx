import "./App.css";

import { BackendStatus } from "./components/BackendStatus";
import { useBackendConnection } from "./hooks/useBackendConnection";

function App() {
  const { state, retry } = useBackendConnection();

  return (
    <main className="app">
      <header className="app__header">
        <h1>PrintFlow</h1>
      </header>
      <BackendStatus state={state} onRetry={retry} />
    </main>
  );
}

export default App;
