import { useCallback, useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { API_BASE } from "../api";
import Sidebar from "../Sidebar";
import "./Workspace.css";

export default function ReviewQueue() {
  const [queue, setQueue] = useState([]);
  const [summary, setSummary] = useState({ pending_count: 0, reviewed_count: 0, changes_requested_count: 0 });
  const [comments, setComments] = useState({});
  const [loading, setLoading] = useState(true);
  const [busyId, setBusyId] = useState(null);
  const [error, setError] = useState("");

  const loadQueue = useCallback(async () => {
    try {
      setLoading(true);
      setError("");
      const response = await fetch(`${API_BASE}/review-queue`);
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || "Could not load the review queue.");
      setQueue(Array.isArray(data.decisions) ? data.decisions : []);
      setSummary({
        pending_count: data.pending_count || 0,
        reviewed_count: data.reviewed_count || 0,
        changes_requested_count: data.changes_requested_count || 0,
      });
    } catch (requestError) {
      setError(requestError.message || "Could not load the review queue.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    const timer = window.setTimeout(loadQueue, 0);
    return () => window.clearTimeout(timer);
  }, [loadQueue]);

  const submitVerdict = async (decisionId, verdict) => {
    try {
      setBusyId(decisionId);
      setError("");
      const response = await fetch(`${API_BASE}/decisions/${decisionId}/review`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ verdict, comment: comments[decisionId] || "" }),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || "Could not submit the review.");
      await loadQueue();
    } catch (requestError) {
      setError(requestError.message || "Could not submit the review.");
    } finally {
      setBusyId(null);
    }
  };

  return (
    <div className="workspace dashboard-workspace">
      <Sidebar activePath="/review-queue" />
      <main className="dashboard-main">
        <section className="dashboard-hero">
          <div className="dashboard-hero-text">
            <span className="eyebrow">REVIEWER WORKSPACE</span>
            <h1>Review Queue</h1>
            <p>Evaluate submitted employee decisions and provide feedback.</p>
          </div>
        </section>

        <div className="dashboard-stats">
          {[
            ["Pending reviews", summary.pending_count],
            ["Reviewed", summary.reviewed_count],
            ["Changes requested", summary.changes_requested_count],
          ].map(([label, count]) => (
            <article className="dashboard-stat-card" key={label}>
              <span className="dashboard-stat-label">{label}</span>
              <strong className="dashboard-stat-number">{count}</strong>
            </article>
          ))}
        </div>

        {error && <div className="access-banner" role="alert">{error}</div>}
        {loading ? (
          <p>Loading review queue...</p>
        ) : queue.length === 0 ? (
          <section className="workspace-card">
            <h2>No decisions awaiting review</h2>
            <p>New employee submissions assigned to you will appear here.</p>
          </section>
        ) : (
          <section className="decision-record-section">
            {queue.map((decision) => (
              <article className="workspace-card" key={decision.id} style={{ marginBottom: 16 }}>
                <span className="eyebrow">DECISION #{decision.id} · {decision.status}</span>
                <h2><Link to={`/decisions/${decision.id}`}>{decision.title}</Link></h2>
                <p>{decision.problem || "No problem statement provided."}</p>
                <label style={{ display: "block", margin: "16px 0 10px" }}>
                  Review feedback
                  <textarea
                    value={comments[decision.id] || ""}
                    onChange={(event) => setComments((current) => ({ ...current, [decision.id]: event.target.value }))}
                    rows={3}
                    maxLength={2000}
                    style={{ display: "block", width: "100%", marginTop: 6 }}
                    placeholder="Add feedback for the decision owner (optional for approval)."
                  />
                </label>
                <div style={{ display: "flex", gap: 10, flexWrap: "wrap" }}>
                  <button className="primary-btn" disabled={busyId === decision.id} onClick={() => submitVerdict(decision.id, "Approve Review")}>
                    Approve Review
                  </button>
                  <button className="secondary-btn" disabled={busyId === decision.id || !(comments[decision.id] || "").trim()} onClick={() => submitVerdict(decision.id, "Request Changes")}>
                    Request Changes
                  </button>
                </div>
              </article>
            ))}
          </section>
        )}
      </main>
    </div>
  );
}
