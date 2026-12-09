# Expert Decision Replay Platform

A workspace for capturing how decisions get made, replaying the reasoning behind
them, and routing them through a manager approval workflow.

- **Frontend** — React + Vite, served in production by nginx
- **Backend** — FastAPI + PyMongo on MongoDB
- **Auth** — signed bearer tokens (HS256 JWT) and PBKDF2-HMAC-SHA256 passwords
- **Documents** — private Supabase Storage bucket; MongoDB stores document metadata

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

Self-service registration defaults to **Employee**. Only enable
`ALLOW_ROLE_ESCALATION_ON_REGISTER=true` for a controlled local demo; never
enable it on a public deployment. An operator can configure a bootstrap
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
4. **Upload** supporting documents to private Supabase Storage (10 MiB default, `MAX_UPLOAD_BYTES`).
5. **Submit for Approval** — the decision moves to *Under Review*.
6. A reviewer handles it in **Review Queue**, then a manager makes the final
decision in **Approval Queue**.
7. Employees, reviewers, and managers can participate in discussions according
   to their decision access. Administrators manage roles and inspect audit logs.

Managers also have **All Team Decisions**, reviewer assignment, approved-decision
archiving, and **Analytics**. Administrators have **User Management**,
**Audit Logs**, **Settings**, and system-wide analytics.

## Supabase Cloud Storage Setup

New decision documents are uploaded by FastAPI to a private Supabase Storage
bucket. MongoDB remains the application database and stores document metadata
only; file binaries are not stored in MongoDB. Supabase's service-role key is
used only by the backend and must never be added to frontend variables such as
`VITE_*`.

### Create the Supabase project and private bucket

1. Create a free account at [supabase.com](https://supabase.com/) and create a
  project. Select a region near the app and save the database password safely.
2. In the project dashboard, open **Storage** and create a bucket named
  `expert-decision-documents`. Leave **Public bucket** disabled. The backend
  also creates the bucket if it is missing and changes a public bucket to
  private when it verifies configuration.
3. Open **Project Settings → API** (or **API Keys**, depending on the current
  dashboard layout). Copy the project URL and the `service_role` secret key.
  Treat the service-role key like a password: it bypasses normal Storage
  policies and belongs only in the backend environment.

### Configure and run

1. Copy the project template to a local, ignored `.env` file:

  ```powershell
  Copy-Item .env.example .env
  ```

2. Set `SUPABASE_URL`, `SUPABASE_SERVICE_ROLE_KEY`, and
  `SUPABASE_STORAGE_BUCKET=expert-decision-documents` in `.env`. Keep the
  existing MongoDB and JWT settings configured as described above. The
  default `MAX_UPLOAD_BYTES=10485760` sets a 10 MiB per-file limit.
3. Confirm `.env` stays local, then start the existing stack:

  ```powershell
  docker compose up --build -d
  ```

4. If running FastAPI outside Docker, use the same `.env` values and start the
  API from `Backend` after installing `requirements.txt`.

When Supabase credentials are empty, the app and MongoDB workflows still start;
the dashboard reports storage as **Not configured**, and cloud upload/access
requests return a service-unavailable response rather than saving files to
local disk. Previously uploaded local attachments remain readable as legacy
files, but new uploads are cloud-only.

### Upload, retrieve, and demonstrate

1. Sign in as an employee and create a decision or open one you own.
2. Add a PDF, DOCX, XLSX, TXT, PNG, JPG, or JPEG in the supporting-documents
  field, or open the decision's **Documents** tab. Upload progress is shown
  while FastAPI streams the selected file to Supabase.
3. Open the decision's **Documents** tab or the global **Documents** page and
  use **View / Download**. FastAPI checks the current user's role and decision
  access before creating a five-minute signed URL. Click again to request a
  fresh URL if it expires. Only the decision owner can delete an attachment.
4. Show the dashboard's storage section for backend-derived provider status,
  bucket name, cloud document count, total cloud file size, and decisions with
  attachments. Then open **Supabase → Storage → expert-decision-documents**
  to show the actual private objects under `decisions/<decision_id>/`.
5. To demonstrate authorization, sign in as an unrelated employee and try the
  same decision. The API denies listing and signing access; knowing a decision
  ID or object path does not grant access. A manager can view documents under
  the platform's existing manager visibility rules.

Implemented cloud functionality includes private bucket provisioning, unique
object paths, server-side file signature and size checks, MongoDB metadata,
short-lived signed reads, authorized deletion, provider health reporting, and
cleanup attempts when metadata persistence fails. The `storage_provider` field
distinguishes Supabase files from legacy local attachments.

### Free-tier limits and costs

Supabase free-plan quotas and overage policies can change. Check the current
[Supabase pricing page](https://supabase.com/pricing) before the demonstration
for storage, bandwidth/egress, request, project-pausing, and backup limits.
Exceeding a plan limit or upgrading can incur charges; do not assume unlimited
free storage. Keep demo documents small and remove them after the evaluation if
you no longer need them.

### Knowledge graph

The graph is built client-side from the caller's accessible decisions,
documents, discussions and team members, linking decisions to the people,
teams, documents, topics and workflow status involved. Filter by node type and
zoom or reset the view. No data crosses the access boundary of the signed-in
user.

---

## Free Cloud Hosting (Demo)

The repository is a Docker Compose application for local development. For a
public demo while retaining its current stack, use Cloudflare Pages for the
React/Vite frontend, Render for the FastAPI Docker service, MongoDB Atlas M0
for MongoDB, and Supabase Storage for private document objects. The included
[`render.yaml`](render.yaml) creates only the API service; it never contains
credentials.

### Deploy MongoDB

1. Create a MongoDB Atlas **M0 Free** cluster and a dedicated database user
  with access only to `decision_platform`.
2. Copy its `mongodb+srv://` URI. Percent-encode reserved characters in the
  username or password.
3. If the Atlas IP access list requires a broad rule because the chosen free
  API host has changing outbound addresses, `0.0.0.0/0` allows connection
  attempts from anywhere. Use a unique, strong database password and a
  least-privilege database user; never use the Atlas account password.
4. Local Compose data is not copied automatically. If you need the existing
  decisions and users, migrate the `decision_platform` database to Atlas
  before switching the deployed API. Keep a backup of the local database.

Atlas M0 currently provides 512 MB. This is for a small demo, not a production
availability or backup plan. Check current provider limits before relying on
free tiers.

### Deploy the API

1. In Render, create a **Blueprint** from this GitHub repository and select the
  `main` branch. Render reads `render.yaml` and prompts for the `sync: false`
  secrets. Choose the **Free** plan.
2. Supply `MONGODB_URI`, `BOOTSTRAP_MANAGER_EMAIL`, and
  `BOOTSTRAP_MANAGER_PASSWORD`. Supply `SUPABASE_URL` as the base project URL
  (no `/rest/v1/`) and a newly rotated server-side Supabase secret key. Keep
  that key in Render's environment settings only.
3. Render generates `JWT_SECRET`. Keep `APP_ENV=production`,
  `ALLOW_ROLE_ESCALATION_ON_REGISTER=false`, and `SEED_DEMO_USERS=false`.
4. Wait for `/health` to pass, then copy the Render service's HTTPS URL. Free
  Render web services sleep after 15 minutes of inactivity and can take about
  a minute to wake. They have 512 MB RAM and 750 shared free instance hours per
  workspace each month; they are not intended for production workloads.

### Deploy the frontend

1. In Cloudflare Pages, connect the GitHub repository and choose **Vite**.
  Set the root directory to `Frontend`, build command to `npm run build`, and
  output directory to `dist`.
2. Add the build environment variable `VITE_API_BASE_URL` with the Render API
  HTTPS URL, without a trailing slash or `/api` suffix.
3. Deploy and copy the resulting `https://<project>.pages.dev` origin.
4. In Render's API service environment, set `CORS_ORIGINS` to that exact
  Cloudflare origin, then redeploy the API. Do not set CORS to `*`.

Cloudflare Pages currently includes 500 builds per month on Free. The public
Pages URL and Render service URL are suitable for a class demo; free service
availability, usage limits, and provider policies can change.

### Verify the hosted demo

1. Open the Cloudflare Pages URL and sign in with the existing migrated account
  or the bootstrap manager account.
2. Check the dashboard for the backend-derived Supabase storage status.
3. Upload a small supported file to a decision. Confirm its object appears in
  the private Supabase bucket and its metadata (not its binary) appears in
  MongoDB Atlas.
4. Test View/Download as an authorized user, then verify an unrelated employee
  is denied access.

The Render free service cold-start, Atlas M0 capacity, Cloudflare build quotas,
and Supabase Storage quotas make this a demonstration deployment, not a
production hosting recommendation.

---

## Tests

Install and run the backend unit tests without a live MongoDB or Supabase project:

```powershell
Push-Location Backend
.\venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\venv\Scripts\python.exe -m pytest -q
Pop-Location
```

The optional Supabase integration test runs only when `SUPABASE_URL` and
`SUPABASE_SERVICE_ROLE_KEY` are configured. It uploads, retrieves through a
signed URL, and deletes a small temporary text object.

The API and browser suites below run against the live stack, so start it first.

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

- **Persistence** — `mongodb_data` is the MongoDB named volume. The
  `uploads_data` volume is retained only for legacy local attachments. New
  document binaries live in Supabase Storage. Use `docker compose down` (not
  `-v`) to keep local data.
- **Indexes** — required MongoDB indexes are created on startup. Existing
  PostgreSQL data is not automatically copied into MongoDB.
- **Connections** — the API reuses one `MongoClient` and leaves pool settings
  at PyMongo defaults. Monitor Atlas/server `connections.current`,
  `connections.available`, and `connections.totalCreated`; tune pool size only
  after observing queueing and confirming the database has capacity.
- **Uploads** — FastAPI validates file signatures, allowed extensions and the
  configured size limit before writing to the private Supabase bucket. Only
  authenticated users with access to the parent decision can obtain a signed
  read URL. `.env` is ignored by Git; never commit the service-role key.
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