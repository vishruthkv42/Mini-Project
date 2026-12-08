# Expert Decision Replay Platform

A workspace for capturing how decisions get made, replaying the reasoning behind
them, and routing them through a manager approval workflow.

- **Frontend** — React 18 + Vite, served in production by nginx
- **Backend** — FastAPI + PyMongo on MongoDB
- **Auth** — signed bearer tokens (HS256 JWT) and PBKDF2-HMAC-SHA256 passwords

---

## Quick start

```bash
cp .env.example .env
# set JWT_SECRET and BOOTSTRAP_MANAGER_* (see "Required configuration")
docker compose up --build -d
```

| Service | URL |
| --- | --- |
| App | http://localhost:5173 |
| API | http://localhost:8000 |
| API docs | http://localhost:8000/docs |
| Health | http://localhost:8000/health |

---

## Required configuration

Two settings must be provided before the stack is usable.

### `JWT_SECRET`

Identity is a signed token, so this secret is what makes a session trustworthy.
Every user, including administrators, can read anything encrypted with it.

```bash
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

With `APP_ENV=production` the API **refuses to start** if `JWT_SECRET` is
missing or shorter than 32 characters. Rotating it invalidates every session,
which is the intended behaviour for a suspected leak.

### `BOOTSTRAP_MANAGER_EMAIL` / `BOOTSTRAP_MANAGER_PASSWORD`

Self-service registration stores the selected role: **Employee**, **Reviewer**,
**Manager**, or **Administrator**. Signup is currently open to all four roles;
for a public deployment, restrict registration or role selection if users must
not grant themselves elevated access. An operator can also configure a bootstrap
manager:

- account does not exist → created as a manager (only when no manager exists yet)
- account exists → promoted to manager

User role changes are performed by an administrator through **User Management**
or `PUT /api/admin/users/{id}/role`.
Administrators can also change the platform name, toggle public registration
and enable maintenance mode in **Settings**. Maintenance mode blocks non-admin
API access while keeping administrator access and health checks available.

---

## Roles and permissions

| Capability | Employee | Reviewer | Manager | Administrator |
| --- | --- | --- | --- | --- |
| Create decisions | yes | no | no | no |
| View decisions | own | employee submissions under review | team-wide | system-wide |
| Submit review verdicts | no | yes | no | no |
| Final approve / reject | no | no | yes | no |
| Assign reviewers / archive approved decisions | no | no | yes | no |
| Participate in decision discussions | own decisions | assigned/unassigned review queue | team-wide | no |
| Documents and knowledge graph | own scope | review scope | team scope | system scope |
| Analytics | no | no | yes | yes |
| Manage users and roles | no | no | no | yes |
| Audit logs and settings | no | no | no | yes |

Employees submit decisions into **Review Queue**. Reviewers approve the review
or request changes. Only decisions that pass review appear in the manager's
**Approval Queue** for final approval or rejection. Administrators manage repository categories and tags, use **User Management**
and **Audit Logs**, and cannot perform review or approval actions.

### Authentication

- `POST /api/login` returns a short-lived `access_token`; the browser sends it as
  `Authorization: Bearer <token>`.
- Identity is **never** taken from a query parameter or request body. Passing
  `?user_id=<someone else>` has no effect — the API trusts the token signature
  and re-reads the user on every request, so role changes and deletions apply
  immediately.
- Tokens default to 8 hours (`JWT_TTL_MINUTES`).
- Passwords are stored as PBKDF2-HMAC-SHA256 (390k iterations). Accounts created
  before hashing was introduced are transparently upgraded on first login.

---

## Feature walkthrough

1. Sign in, then **New Decision** with a title, category, problem and reasoning.
2. Add **alternatives** and pros/cons on the decision's Alternatives tab.
3. Add **discussion** entries; tick *Mark as meeting note* for meeting records.
4. **Upload** supporting documents (25 MB default, `MAX_UPLOAD_BYTES`).
5. **Submit for Approval** — the decision moves to *Under Review*.
6. A reviewer handles it in **Review Queue**, then a manager makes the final
decision in **Approval Queue**.
7. Employees, reviewers, and managers can participate in discussions according
   to their decision access. Administrators manage roles and inspect audit logs.

Managers also have **All Team Decisions**, reviewer assignment, approved-decision
archiving, and **Analytics**. Administrators have **User Management**,
**Audit Logs**, **Settings**, and system-wide analytics.

### Knowledge graph

The graph is built client-side from the caller's accessible decisions,
documents, discussions and team members, linking decisions to the people,
teams, documents, topics and workflow status involved. Filter by node type and
zoom or reset the view. No data crosses the access boundary of the signed-in
user.

---

## Tests

The suites run against the live stack, so start it first.

```bash
# API: 151 checks
python tests/api-e2e.py

# Run it through nginx instead of the backend origin
API_BASE=http://localhost:5173/api python tests/api-e2e.py

# Browser: 56 checks (needs Playwright on NODE_PATH)
set NODE_PATH=C:\Users\hp\.agents\skills\playwright\node_modules
node tests/ui-e2e.mjs
```

The API suite covers registration and login, token rejection (forged, missing,
wrong scheme), role promotion and its guards, the full decision lifecycle,
alternatives, reviews, outcomes, discussions, document upload and download,
the approval workflow, notifications, analytics, audit scoping, delete
cascade with audit preservation, SQL-injection attempts, and nginx proxying.

The browser suite walks employee and manager journeys, role-based navigation and
route guards, the approval round trip, uploads, theming, notifications, logout,
deep links, mobile viewport, and fails on any unexpected console error or
non-2xx API response.

---

## Local port conflicts

Native tooling on a development machine can silently shadow the ports Docker
publishes. A host or WSL process bound to `127.0.0.1` wins over the Docker
proxy, so the container looks broken while it is actually healthy:

```powershell
# see who really owns a port
Get-NetTCPConnection -LocalPort 27017 -State Listen |
  Select-Object LocalAddress, OwningProcess
```

**Use `localhost`, not `127.0.0.1`.** Both reach the same container, but
`127.0.0.1` is the address that other local software tends to claim.

If another MongoDB already owns 27017, publish the containerised one
elsewhere:

```env
MONGO_PORT=27018
```

### Connecting the API to MongoDB

The Compose stack connects the backend to the `mongo` service automatically.
For a backend started directly on the host, copy `.env.example` to `.env` and
set the local connection string:

```env
MONGODB_URI=mongodb://edrp:local-only-change-me@localhost:27017/decision_platform?authSource=admin
MONGO_DB_NAME=decision_platform
```

For MongoDB Atlas, create a database user, allow the application host in the
Atlas network access list, then use the URI Atlas provides:

```env
MONGODB_URI=mongodb+srv://<user>:<URL_ENCODED_PASSWORD>@<cluster-host>/decision_platform?retryWrites=true&w=majority
MONGO_DB_NAME=decision_platform
```

Percent-encode reserved characters in credentials. Keep `.env` private and
never commit connection strings containing passwords.

Start the API from `Backend` after setting the environment, then check
`http://localhost:8001/health`:

```powershell
uvicorn main:app --reload --port 8001
```

## Operational notes

- **Persistence** — `mongodb_data` and `uploads_data` are named volumes. Use
  `docker compose down` (not `-v`) to keep them.
- **Indexes** — required MongoDB indexes are created on startup. Existing
  PostgreSQL data is not automatically copied into MongoDB.
- **Connections** — the API reuses one `MongoClient` and leaves pool settings
  at PyMongo defaults. Monitor Atlas/server `connections.current`,
  `connections.available`, and `connections.totalCreated`; tune pool size only
  after observing queueing and confirming the database has capacity.
- **Uploads** — filenames are sanitized and stored under a unique generated
  name, restricted by extension allowlist and size limit. Only authenticated
  users with access to the parent decision can download them.
- **CORS** — not needed in Docker, because nginx proxies `/api` on the same
  origin. Set `CORS_ORIGINS` only for `npm run dev`.
- **Uvicorn** — runs single-process. Scale with
  `docker compose up --scale backend=N` behind a load balancer.

### Before going live

- [ ] `APP_ENV=production`
- [ ] Fresh `JWT_SECRET` (≥ 32 chars) and strong MongoDB credentials
- [ ] `SEED_DEMO_USERS=false`, `ALLOW_ROLE_ESCALATION_ON_REGISTER=false`
- [ ] `CORS_ORIGINS` narrowed to the real frontend origin
- [ ] TLS terminated in front of nginx; remove the published MongoDB port
      (`MONGO_PORT`) if the database need not be reachable from the host
- [ ] Rotate any credential that has appeared in `.env` or a commit — including
      unrelated API keys stored there
- [ ] Automated database backups for `mongodb_data`