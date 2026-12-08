import { useEffect } from "react";
import {
  BrowserRouter,
  Navigate,
  Route,
  Routes,
  useLocation,
} from "react-router-dom";

import { applyTheme } from "./theme";
import { API_BASE, getAccessToken, getCurrentUser, hasRole } from "./api";
import Login from "./pages/Login";
import Register from "./pages/Register";
import Dashboard from "./pages/Dashboard";
import DecisionForm from "./pages/DecisionForm";
import DecisionDetail from "./pages/DecisionDetail";
import ModulePage from "./pages/ModulePage";
import Approvals from "./pages/Approvals";
import MyDecisions from "./pages/MyDecisions";
import AuditLogs from "./pages/AuditLogs";
import ReviewQueue from "./pages/ReviewQueue";
import UserManagement from "./pages/UserManagement";

const ROLE_HOME = "/dashboard";

/**
 * Blocks workspace routes for signed-out visitors and for employees trying to
 * open manager-only screens. The backend enforces the same rules; this only
 * avoids showing a screen the user cannot use.
 */
function RequireAuth({ children, roles }) {
  const location = useLocation();
  const user = getCurrentUser();

  // A stored user without an access token is a half-finished session: the
  // token is the actual credential, so send them back to sign in again.
  if (!user?.id || !getAccessToken()) {
    return <Navigate to="/login" replace state={{ from: location }} />;
  }

  if (roles && !hasRole(user, roles)) {
    return <Navigate to={ROLE_HOME} replace />;
  }

  return children;
}

function App() {
  useEffect(() => {
    applyTheme();
    let active = true;
    fetch(`${API_BASE}/system-settings`)
      .then(async (response) => {
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || "Could not load platform settings.");
        if (active && data.site_name) document.title = data.site_name;
      })
      .catch((error) => console.error("Could not load platform title:", error));
    return () => {
      active = false;
    };
  }, []);

  return (
    <BrowserRouter>
      <Routes>
        {/* =====================================================
            PUBLIC
            ===================================================== */}

        <Route path="/" element={<Login />} />
        <Route path="/login" element={<Login />} />
        <Route path="/register" element={<Register />} />

        {/* =====================================================
            WORKSPACE
            ===================================================== */}

        <Route
          path="/dashboard"
          element={
            <RequireAuth>
              <Dashboard />
            </RequireAuth>
          }
        />

        <Route
          path="/my-decisions"
          element={
            <RequireAuth roles={["employee", "manager"]}>
              <MyDecisions />
            </RequireAuth>
          }
        />

        <Route
          path="/decisions/new"
          element={
            <RequireAuth roles={["employee"]}>
              <DecisionForm />
            </RequireAuth>
          }
        />

        <Route
          path="/decisions/:id"
          element={
            <RequireAuth roles={["employee", "reviewer", "manager", "administrator"]}>
              <DecisionDetail />
            </RequireAuth>
          }
        />

        <Route
          path="/teams"
          element={
            <RequireAuth roles={["manager"]}>
              <ModulePage title="Teams" />
            </RequireAuth>
          }
        />

        <Route
          path="/discussions"
          element={
            <RequireAuth roles={["employee", "reviewer", "manager"]}>
              <ModulePage title="Discussions" />
            </RequireAuth>
          }
        />

        {/* =====================================================
            MILESTONE 3 - MANAGER APPROVALS
            ===================================================== */}

        <Route
          path="/approvals"
          element={
            <RequireAuth roles={["manager"]}>
              <Approvals />
            </RequireAuth>
          }
        />

        <Route
          path="/review-queue"
          element={
            <RequireAuth roles={["reviewer"]}>
              <ReviewQueue />
            </RequireAuth>
          }
        />

        <Route
          path="/audit-logs"
          element={
            <RequireAuth roles={["administrator"]}>
              <AuditLogs />
            </RequireAuth>
          }
        />

        <Route
          path="/admin/users"
          element={
            <RequireAuth roles={["administrator"]}>
              <UserManagement />
            </RequireAuth>
          }
        />

        {/* =====================================================
            KNOWLEDGE MODULES
            ===================================================== */}

        <Route
          path="/documents"
          element={
            <RequireAuth roles={["employee", "reviewer", "manager", "administrator"]}>
              <ModulePage title="Documents" />
            </RequireAuth>
          }
        />

        <Route
          path="/knowledge-graph"
          element={
            <RequireAuth roles={["employee", "reviewer", "manager", "administrator"]}>
              <ModulePage title="Knowledge Graph" />
            </RequireAuth>
          }
        />

        <Route
          path="/analytics"
          element={
            <RequireAuth roles={["manager", "administrator"]}>
              <ModulePage title="Analytics" />
            </RequireAuth>
          }
        />

        <Route
          path="/profile"
          element={
            <RequireAuth>
              <ModulePage title="Profile" />
            </RequireAuth>
          }
        />

        <Route
          path="/settings"
          element={
            <RequireAuth roles={["administrator"]}>
              <ModulePage title="Settings" />
            </RequireAuth>
          }
        />

        {/* =====================================================
            UNKNOWN PAGE
            ===================================================== */}

        <Route path="*" element={<Navigate to="/dashboard" replace />} />
      </Routes>
    </BrowserRouter>
  );
}

export default App;