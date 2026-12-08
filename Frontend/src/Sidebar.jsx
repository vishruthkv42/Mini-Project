import { useEffect, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { API_BASE, getCurrentUser, logout, normalizeRole } from "./api";
import "./pages/Workspace.css";

const ITEMS = [
  { to: "/dashboard", icon: "◈", label: "Dashboard", roles: ["employee", "reviewer", "manager", "administrator"] },
  { to: "/my-decisions", icon: "▣", label: "My Decisions", roles: ["employee"] },
  { to: "/decisions/new", icon: "＋", label: "New Decision", roles: ["employee"] },
  { to: "/review-queue", icon: "⌕", label: "Review Queue", roles: ["reviewer"] },
  { to: "/approvals", icon: "✓", label: "Approval Queue", roles: ["manager"] },
  { to: "/my-decisions", icon: "▣", label: "All Team Decisions", roles: ["manager"] },
  { to: "/discussions", icon: "◌", label: "Discussions", roles: ["employee", "reviewer", "manager"] },
  { to: "/admin/users", icon: "♙", label: "User Management", roles: ["administrator"] },
  { to: "/documents", icon: "▤", label: "Documents", roles: ["employee", "reviewer", "manager", "administrator"] },
  { to: "/knowledge-graph", icon: "◉", label: "Knowledge Graph", roles: ["employee", "reviewer", "manager", "administrator"] },
  { to: "/analytics", icon: "◒", label: "Analytics", roles: ["manager", "administrator"] },
  { to: "/audit-logs", icon: "▤", label: "Audit Logs", roles: ["administrator"] },
  { to: "/settings", icon: "⚙", label: "Settings", roles: ["administrator"] },
];

export default function Sidebar({ activePath }) {
  const navigate = useNavigate();
  const user = getCurrentUser();
  const [siteName, setSiteName] = useState("Expert Decision Replay Platform");
  const role = normalizeRole(user?.role);
  const items = ITEMS.filter((item) => item.roles.includes(role));

  useEffect(() => {
    let active = true;
    fetch(`${API_BASE}/system-settings`)
      .then(async (response) => {
        const data = await response.json().catch(() => ({}));
        if (!response.ok) throw new Error(data.detail || "Could not load platform settings.");
        if (active && data.site_name) setSiteName(data.site_name);
      })
      .catch((error) => console.error("Could not load platform name:", error));
    return () => {
      active = false;
    };
  }, []);

  const handleLogout = () => {
    logout();
    navigate("/login");
  };

  return (
    <aside className="app-sidebar">
      <div className="sidebar-brand">
        <div className="sidebar-logo">ED</div>
        <div className="sidebar-brand-text">
          <strong>{siteName}</strong>
          <span>Decision Intelligence Platform</span>
        </div>
      </div>

      <div className="sidebar-divider" />
      <div className="sidebar-section-title">WORKSPACE</div>
      <nav className="sidebar-nav">
        {items.map((item) => (
          <Link
            key={item.to + item.label}
            to={item.to}
            className={`sidebar-link${activePath === item.to ? " active" : ""}`}
          >
            <span className="sidebar-icon">{item.icon}</span>
            <span>{item.label}</span>
          </Link>
        ))}
      </nav>

      <div className="sidebar-bottom">
        <div className="sidebar-role-card">
          <div className="sidebar-role-avatar">
            {user?.name?.charAt(0)?.toUpperCase() || "U"}
          </div>
          <div>
            <strong>{user?.name || "User"}</strong>
            <span>{role.charAt(0).toUpperCase() + role.slice(1)}</span>
          </div>
        </div>

        <button className="sidebar-logout" onClick={handleLogout}>
          <span>↪</span>
          Logout
        </button>
      </div>
    </aside>
  );
}
