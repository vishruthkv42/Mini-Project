import { useCallback, useEffect, useState } from "react";
import { API_BASE, getCurrentUser, normalizeRole } from "../api";
import Sidebar from "../Sidebar";
import "./Workspace.css";

const ROLES = ["employee", "reviewer", "manager", "administrator"];
const labelRole = (role) => role.charAt(0).toUpperCase() + role.slice(1);

export default function UserManagement() {
  const currentUser = getCurrentUser();
  const [users, setUsers] = useState([]);
  const [loading, setLoading] = useState(true);
  const [savingId, setSavingId] = useState(null);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const loadUsers = useCallback(async () => {
    try {
      setLoading(true);
      setError("");
      const response = await fetch(`${API_BASE}/admin/users`);
      const data = await response.json().catch(() => []);
      if (!response.ok) throw new Error(data.detail || "Could not load users.");
      setUsers(Array.isArray(data) ? data : []);
    } catch (requestError) {
      setError(requestError.message || "Could not load users.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(loadUsers, 0);
    return () => window.clearTimeout(timer);
  }, [loadUsers]);

  const updateRole = async (user, role) => {
    if (role === normalizeRole(user.role)) return;
    try {
      setSavingId(user.id);
      setError("");
      setNotice("");
      const response = await fetch(`${API_BASE}/admin/users/${user.id}/role`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ role }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || "Could not update the user's role.");
      setUsers((current) => current.map((item) => item.id === user.id ? { ...item, role } : item));
      setNotice(`Updated ${user.name}'s role to ${labelRole(role)}.`);
    } catch (requestError) {
      setError(requestError.message || "Could not update the user's role.");
    } finally {
      setSavingId(null);
    }
  };

  return (
    <div className="workspace dashboard-workspace">
      <Sidebar activePath="/admin/users" />
      <main className="dashboard-main">
        <section className="dashboard-hero">
          <div className="dashboard-hero-text">
            <span className="eyebrow">ADMINISTRATOR WORKSPACE</span>
            <h1>User Management</h1>
            <p>Manage user accounts and assign platform roles.</p>
          </div>
        </section>
        {error && <div className="access-banner" role="alert">{error}</div>}
        {notice && <div className="access-banner" role="status">{notice}</div>}
        <section className="decision-record-section">
          {loading ? <p>Loading users...</p> : users.map((user) => {
            const isSelf = Number(user.id) === Number(currentUser?.id);
            return (
              <article className="workspace-card" key={user.id} style={{ display: "flex", justifyContent: "space-between", alignItems: "center", gap: 20, marginBottom: 12, flexWrap: "wrap" }}>
                <div>
                  <h2 style={{ margin: "0 0 4px" }}>{user.name}</h2>
                  <p style={{ margin: 0 }}>{user.email}</p>
                </div>
                <label>
                  Role
                  <select
                    value={normalizeRole(user.role)}
                    disabled={savingId === user.id || isSelf}
                    onChange={(event) => updateRole(user, event.target.value)}
                    style={{ display: "block", marginTop: 6 }}
                    aria-label={`Role for ${user.name}`}
                  >
                    {ROLES.map((role) => <option value={role} key={role}>{labelRole(role)}</option>)}
                  </select>
                </label>
                {isSelf && <small>Your own role cannot be changed here.</small>}
              </article>
            );
          })}
        </section>
      </main>
    </div>
  );
}
