import { Link, Route, Routes } from "react-router-dom";
import AuditPage from "./pages/AuditPage";
import DashboardPage from "./pages/DashboardPage";
import TransfersPage from "./pages/TransfersPage";
import { useAuth } from "./auth/AuthProvider";

function AuthControls() {
  const { config, loading, entraSignedIn, signIn, signOut } = useAuth();

  if (loading || !config?.entra_enabled) {
    return null;
  }

  return (
    <div className="auth-controls">
      {entraSignedIn ? (
        <button type="button" onClick={() => void signOut()}>
          Sign out
        </button>
      ) : (
        <button type="button" onClick={() => void signIn()}>
          Sign in with Microsoft
        </button>
      )}
    </div>
  );
}

export default function App() {
  return (
    <div className="layout">
      <header className="header">
        <h1>Kuyasa SFTP</h1>
        <nav>
          <Link to="/">Dashboard</Link>
          <Link to="/transfers">Transfers</Link>
          <Link to="/audit">Audit Log</Link>
        </nav>
        <AuthControls />
      </header>
      <main className="content">
        <Routes>
          <Route path="/" element={<DashboardPage />} />
          <Route path="/transfers" element={<TransfersPage />} />
          <Route path="/audit" element={<AuditPage />} />
        </Routes>
      </main>
    </div>
  );
}