"""Expert Decision Replay Platform - FastAPI application."""

import os
import re
import shutil
import unicodedata
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Optional

from fastapi import (
    Depends,
    FastAPI,
    File,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from database import (
    Session,
    SessionLocal,
    close_client,
    database,
    ensure_indexes,
    get_db,
    wait_for_database,
)
from models import (
    Alternative,
    Approval,
    AuditLog,
    Comment,
    Decision,
    DecisionHistory,
    Document,
    KnowledgeRepositoryConfig,
    Notification,
    Outcome,
    Review,
    User,
)
from schemas import (
    AlternativeCreate,
    AlternativeOut,
    ApprovalDecision,
    CommentCreate,
    CommentOut,
    DecisionCreate,
    DecisionEditUpdate,
    DocumentOut,
    OutcomeCreate,
    OutcomeOut,
    ReviewCreate,
    ReviewOut,
    ReviewerAssignment,
    ReviewVerdict,
    RepositoryTaxonomyUpdate,
    SystemSettingsUpdate,
    UserCreate,
    UserLogin,
    UserOut,
    UserRoleUpdate,
)
from security import (
    hash_password,
    is_hashed,
    is_administrator_role,
    is_manager_role,
    normalise_role,
    normalise_role_for_storage,
    verify_password,
)
from tokens import (
    create_access_token,
    decode_access_token,
    get_signing_secret,
)
from storage import (
    DEFAULT_STORAGE_BUCKET,
    SIGNED_URL_TTL_SECONDS,
    StorageError,
    StorageNotConfiguredError,
    StorageUnavailableError,
    SupabaseStorageService,
    validate_document_content,
)

# ============================================================
# CONFIGURATION
# ============================================================

UPLOAD_DIR = os.path.abspath(
    os.getenv("UPLOAD_DIR", os.path.join(os.path.dirname(__file__), "uploads"))
)

MAX_UPLOAD_BYTES = int(os.getenv("MAX_UPLOAD_BYTES", str(10 * 1024 * 1024)))
UPLOAD_CHUNK_SIZE = 1024 * 1024

BLOCKED_EXTENSIONS = {
    "exe", "dll", "so", "bat", "cmd", "com", "scr", "msi", "jar",
    "sh", "bash", "zsh", "ps1", "vbs", "js", "jsp", "php", "phtml",
    "py", "pyc", "rb", "pl", "cgi", "htaccess", "app", "apk", "deb", "rpm",
}

ALLOWED_EXTENSIONS = {"pdf", "docx", "xlsx", "txt", "png", "jpg", "jpeg"}

_storage_service: SupabaseStorageService | None = None


def get_storage_service() -> SupabaseStorageService:
    global _storage_service
    if _storage_service is None:
        _storage_service = SupabaseStorageService.from_environment()
    return _storage_service


def _cors_origins() -> list[str]:
    raw = os.getenv("CORS_ORIGINS", "")
    origins = [item.strip() for item in raw.split(",") if item.strip()]
    if origins:
        return origins

    return [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
    ]


# ============================================================
# APPLICATION LIFETIME
# ============================================================

@asynccontextmanager
async def lifespan(app: FastAPI):
    os.makedirs(UPLOAD_DIR, exist_ok=True)

    # Fail fast rather than accepting requests we cannot authenticate: a bad
    # signing secret is a deployment error, not something to discover later.
    get_signing_secret()

    database_ready = wait_for_database(
        timeout=int(os.getenv("DB_WAIT_TIMEOUT", "90"))
    )

    if database_ready:
        ensure_indexes()
    else:
        # Start anyway so /health reports the real state instead of the
        # container crash-looping. Every endpoint will fail until the database
        # is reachable, which is the honest outcome for a misconfigured
        # MONGODB_URI. Touching the client here would raise and abort startup,
        # defeating the point of this branch.
        print(
            "[startup] database is not reachable; serving /health only",
            flush=True,
        )
        try:
            yield
        finally:
            close_client()
        return

    wants_seed = os.getenv("SEED_DEMO_USERS", "false").strip().lower() in {
        "1",
        "true",
        "yes",
    }
    wants_bootstrap = bool((os.getenv("BOOTSTRAP_MANAGER_EMAIL") or "").strip())

    if wants_seed or wants_bootstrap:
        try:
            import seed

            if wants_seed:
                seed.seed()
            elif wants_bootstrap:
                # Indexes are created during startup.
                db = SessionLocal()
                try:
                    print(
                        f"[startup] bootstrap manager: {seed.bootstrap_manager(db)}",
                        flush=True,
                    )
                finally:
                    db.close()
        except Exception as exc:  # noqa: BLE001 - seeding must not block startup
            print(f"[startup] demo seed failed: {exc}", flush=True)

    try:
        yield
    finally:
        close_client()


app = FastAPI(
    title="Expert Decision Replay Platform",
    version="1.0.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=_cors_origins(),
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


# ============================================================
# HELPERS
# ============================================================

class Principal:
    """Authenticated caller, resolved from a signed access token."""

    __slots__ = ("id", "name", "email", "role")

    def __init__(self, user: User):
        self.id = user.id
        self.name = user.name
        self.email = user.email
        self.role = normalise_role(user.role)

    @property
    def is_manager(self) -> bool:
        return is_manager_role(self.role)

    @property
    def is_administrator(self) -> bool:
        return is_administrator_role(self.role)

def get_principal(
    authorization: Optional[str] = Header(default=None),
) -> Principal:
    """
    Resolve the caller from their signed access token.

    Identity is never taken from a request parameter or body, so a caller
    cannot act as another user by editing a URL. The token is verified against
    the server signing secret, and the user is re-read from the database on
    every request so role changes and deletions take effect immediately.
    """

    if not authorization:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    scheme, _, token = authorization.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        claims = decode_access_token(token.strip())
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    try:
        user_id = int(claims["sub"])
    except (KeyError, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Malformed session token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    db = SessionLocal()
    try:
        user = db.find_one(User, {"id": user_id})
        if not user:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Account no longer exists",
                headers={"WWW-Authenticate": "Bearer"},
            )
        system_config = db.find_one(KnowledgeRepositoryConfig, {})
        if system_config and system_config.maintenance_mode and not is_administrator_role(user.role):
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="The platform is in maintenance mode. Please try again later.",
            )
        return Principal(user)
    finally:
        db.close()


CurrentUser = Depends(get_principal)
DbSession = Depends(get_db)


def require_role(principal: Principal, *roles: str) -> Principal:
    if principal.role not in roles:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Access requires one of these roles: {', '.join(roles)}",
        )
    return principal


def require_manager(principal: Principal) -> Principal:
    return require_role(principal, "manager")


def require_administrator(principal: Principal) -> Principal:
    return require_role(principal, "administrator")


def require_employee(principal: Principal) -> Principal:
    return require_role(principal, "employee")


def require_reviewer(principal: Principal) -> Principal:
    return require_role(principal, "reviewer")


def require_discussion_role(principal: Principal) -> Principal:
    return require_role(principal, "employee", "reviewer", "manager")


def load_decision(db: Session, decision_id: int) -> Decision:
    decision = db.find_one(Decision, {"id": decision_id})
    if not decision:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Decision not found",
        )
    return decision


def load_decision_for(principal: Principal, db: Session, decision_id: int) -> Decision:
    """Fetch a decision and enforce owner-or-manager visibility."""

    decision = load_decision(db, decision_id)

    if principal.is_manager or principal.is_administrator:
        return decision

    if principal.role == "reviewer":
        owner = db.find_one(User, {"id": decision.user_id}) if decision.user_id else None
        if (
            decision.status == "Under Review"
            and decision.reviewer_id in (None, principal.id)
            and owner is not None
            and normalise_role(owner.role) == "employee"
        ):
            return decision

    if decision.user_id != principal.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="You do not have access to this decision",
        )

    return decision


def can_read_document(
    principal: Principal, document: Document, db: Session
) -> bool:
    if principal.is_manager or principal.is_administrator:
        return True

    if document.uploaded_by == principal.id:
        return True

    decision = db.find_one(Decision, {"id": document.decision_id})
    if principal.role == "reviewer" and decision:
        owner = db.find_one(User, {"id": decision.user_id}) if decision.user_id else None
        return bool(
            decision.status == "Under Review"
            and decision.reviewer_id in (None, principal.id)
            and owner
            and normalise_role(owner.role) == "employee"
        )
    return bool(decision and decision.user_id == principal.id)


def create_notification(
    db: Session,
    user_id: int,
    title: str,
    message: str,
    notification_type: str = "info",
    decision_id: Optional[int] = None,
) -> Notification:
    notification = Notification(
        user_id=user_id,
        decision_id=decision_id,
        title=title,
        message=message,
        notification_type=notification_type,
        is_read=False,
    )
    db.add(notification)
    return notification


def log_audit(
    db: Session,
    action: str,
    description: Optional[str] = None,
    user_id: Optional[int] = None,
    user_name: Optional[str] = None,
    user_role: Optional[str] = None,
    decision_id: Optional[int] = None,
) -> Optional[AuditLog]:
    """Create an organizational audit log record."""

    try:
        if user_id and (not user_name or not user_role):
            user = db.find_one(User, {"id": user_id})
            if user:
                user_name = user_name or user.name
                user_role = user_role or user.role

        entry = AuditLog(
            user_id=user_id,
            user_name=user_name or "System",
            user_role=user_role or "System",
            action=action,
            decision_id=decision_id,
            description=description,
            timestamp=datetime.now(timezone.utc),
        )
        db.add(entry)
        return entry
    except Exception as exc:  # noqa: BLE001 - auditing must never break a request
        print(f"[audit] failed to record '{action}': {exc}", flush=True)
        return None


def audit_for(
    principal: Optional[Principal],
    action: str,
    description: str,
    decision_id: Optional[int] = None,
) -> dict:
    return {
        "user_id": principal.id if principal else None,
        "user_name": principal.name if principal else None,
        "user_role": principal.role if principal else None,
        "action": action,
        "description": description,
        "decision_id": decision_id,
    }


def safe_filename(raw: Optional[str]) -> str:
    """
    Reduce an uploaded filename to a safe, path-free basename.

    Prevents directory traversal (`../../etc/passwd`) and collisions with
    reserved Windows device names.
    """

    name = unicodedata.normalize("NFKD", raw or "").encode("ascii", "ignore").decode("ascii")
    name = os.path.basename(name.replace("\\", "/"))
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._-")
    name = re.sub(r"_{2,}", "_", name)

    if not name:
        name = "upload"

    stem, dot, extension = name.rpartition(".")
    if not dot:
        stem, extension = name, ""

    stem = (stem or "upload")[:150]
    extension = extension[:16]

    reserved = {
        "con", "prn", "aux", "nul",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
    if stem.lower() in reserved:
        stem = f"_{stem}"

    return f"{stem}.{extension}" if extension else stem


def validate_upload(filename: str) -> None:
    extension = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""

    if extension in BLOCKED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Files of type '{extension}' cannot be uploaded",
        )

    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Unsupported file type '{extension or 'unknown'}'. "
                "Allowed: " + ", ".join(sorted(ALLOWED_EXTENSIONS))
            ),
        )


def resolve_document_path(stored_path: str) -> str:
    """Resolve a stored document path against the upload root."""

    candidate = os.path.abspath(stored_path)

    if os.path.isfile(candidate):
        return candidate

    # New records store a path relative to the upload root.
    relative = os.path.abspath(os.path.join(UPLOAD_DIR, stored_path))
    if os.path.isfile(relative):
        return relative

    # Legacy rows stored "uploads/<decision>/<name>" relative to the CWD.
    legacy = os.path.abspath(
        os.path.join(
            UPLOAD_DIR, os.path.basename(os.path.dirname(stored_path)), os.path.basename(stored_path)
        )
    )
    if os.path.isfile(legacy):
        return legacy

    raise FileNotFoundError(stored_path)


def delete_document_file(stored_path: str) -> None:
    try:
        path = resolve_document_path(stored_path)
    except FileNotFoundError:
        return

    try:
        os.remove(path)
    except OSError as exc:
        print(f"[uploads] could not delete {stored_path}: {exc}", flush=True)


# ============================================================
# ERROR HANDLING
# ============================================================

@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=getattr(exc, "headers", None),
    )


# ============================================================
# BASIC
# ============================================================

@app.get("/")
def home():
    return {
        "message": "Expert Decision Replay Platform Backend",
        "docs": "/docs",
        "health": "/health",
    }


@app.get("/health")
def health():
    database_ok = True
    detail = "connected"

    try:
        database.command("ping")
    except Exception as exc:  # noqa: BLE001
        database_ok = False
        detail = exc.__class__.__name__

    payload = {
        "status": "healthy" if database_ok else "degraded",
        "database": "connected" if database_ok else "unavailable",
        "database_detail": detail,
    }

    if not database_ok:
        return JSONResponse(status_code=503, content=payload)

    return payload


# ============================================================
# USERS
# ============================================================

@app.post("/register", status_code=status.HTTP_201_CREATED)
def register_user(payload: UserCreate, db: Session = DbSession):
    """
    Create a self-service account, defaulting to employee unless escalation is enabled.
    """

    system_config = db.find_one(KnowledgeRepositoryConfig, {})
    if system_config and not system_config.registration_enabled:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Public registration is disabled",
        )

    existing = db.find_one(User, {"email": payload.email})
    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Email already registered",
        )

    allow_role_escalation = (
        os.getenv("ALLOW_ROLE_ESCALATION_ON_REGISTER", "false").strip().lower()
        in {"1", "true", "yes", "on"}
    )
    requested_role = normalise_role_for_storage(
        payload.role if allow_role_escalation else "employee"
    )

    user = User(
        name=payload.name,
        email=payload.email,
        password=hash_password(payload.password),
        role=requested_role,
    )

    db.add(user)
    db.commit()

    log_audit(
        db,
        action="User registered",
        description=f"New {user.role} account created for {user.name} ({user.email})",
        user_id=user.id,
        user_name=user.name,
        user_role=user.role,
    )
    db.commit()

    return {
        "message": "Registration successful",
        "user_id": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.role,
    }


@app.post("/login")
def login_user(payload: UserLogin, db: Session = DbSession):
    user = db.find_one(User, {"email": payload.email})

    # Same response for unknown user and wrong password.
    if not user or not verify_password(payload.password, user.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid email or password",
        )

    system_config = db.find_one(KnowledgeRepositoryConfig, {})
    if system_config and system_config.maintenance_mode and not is_administrator_role(user.role):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The platform is in maintenance mode. Please try again later.",
        )

    # Transparently upgrade accounts created before hashing was introduced.
    if not is_hashed(user.password):
        user.password = hash_password(payload.password)
        db.add(user)

    log_audit(
        db,
        action="User login",
        description=f"User {user.name} ({user.email}) logged in",
        user_id=user.id,
        user_name=user.name,
        user_role=user.role,
    )
    db.commit()

    access_token, expires_in = create_access_token(
        user_id=user.id,
        email=user.email,
        role=user.role,
    )

    return {
        "message": "Login successful",
        "access_token": access_token,
        "token_type": "bearer",
        "expires_in": expires_in,
        "user_id": user.id,
        "name": user.name,
        "email": user.email,
        "role": user.role,
    }


@app.get("/users", response_model=list[UserOut])
@app.get("/admin/users", response_model=list[UserOut])
def get_users(principal: Principal = CurrentUser, db: Session = DbSession):
    """Administrator-only directory. Password hashes are never returned."""

    require_administrator(principal)

    return db.find(User, sort=[("id", 1)])


@app.get("/reviewers")
def get_reviewers(principal: Principal = CurrentUser, db: Session = DbSession):
    """Return the reviewer directory for manager assignment workflows."""

    require_manager(principal)
    reviewers = [
        user for user in db.find(User, sort=[("id", 1)])
        if normalise_role(user.role) == "reviewer"
    ]
    return [
        {"id": user.id, "name": user.name, "email": user.email, "role": "reviewer"}
        for user in reviewers
    ]


DEFAULT_REPOSITORY_CATEGORIES = [
    "Technology", "Finance", "Hiring", "Product",
    "Operations", "Strategy", "Other",
]


@app.get("/repository-taxonomy")
def get_repository_taxonomy(
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    config = db.find_one(KnowledgeRepositoryConfig, {})
    if config:
        return {"categories": config.categories, "tags": config.tags}
    return {"categories": DEFAULT_REPOSITORY_CATEGORIES, "tags": []}


def _system_settings_payload(config: KnowledgeRepositoryConfig | None) -> dict[str, Any]:
    return {
        "site_name": config.site_name if config else "Expert Decision Replay Platform",
        "registration_enabled": config.registration_enabled if config else True,
        "maintenance_mode": config.maintenance_mode if config else False,
    }


@app.get("/system-settings")
def get_public_system_settings(db: Session = DbSession):
    """Expose only branding and availability flags needed by public screens."""

    config = db.find_one(KnowledgeRepositoryConfig, {})
    return _system_settings_payload(config)


@app.get("/admin/system-settings")
def get_admin_system_settings(
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_administrator(principal)
    return _system_settings_payload(db.find_one(KnowledgeRepositoryConfig, {}))


@app.put("/admin/system-settings")
def update_system_settings(
    payload: SystemSettingsUpdate,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_administrator(principal)
    config = db.find_one(KnowledgeRepositoryConfig, {})
    if config is None:
        config = KnowledgeRepositoryConfig(
            categories=DEFAULT_REPOSITORY_CATEGORIES.copy(),
        )
    config.site_name = payload.site_name
    config.registration_enabled = payload.registration_enabled
    config.maintenance_mode = payload.maintenance_mode
    db.add(config)
    log_audit(
        db,
        action="System settings updated",
        description="Site name, registration, or maintenance settings updated",
        user_id=principal.id,
        user_name=principal.name,
        user_role=principal.role,
    )
    db.commit()
    return _system_settings_payload(config)


@app.put("/admin/repository-taxonomy")
def update_repository_taxonomy(
    payload: RepositoryTaxonomyUpdate,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_administrator(principal)
    config = db.find_one(KnowledgeRepositoryConfig, {})
    if config is None:
        config = KnowledgeRepositoryConfig(
            categories=payload.categories,
            tags=payload.tags,
        )
    else:
        config.categories = payload.categories
        config.tags = payload.tags
    db.add(config)
    log_audit(
        db,
        action="Repository taxonomy updated",
        description="Knowledge repository categories and tags updated",
        user_id=principal.id,
        user_name=principal.name,
        user_role=principal.role,
    )
    db.commit()
    return {"categories": config.categories, "tags": config.tags}


@app.put("/users/{user_id}/role")
@app.put("/admin/users/{user_id}/role")
def update_user_role(
    user_id: int,
    payload: UserRoleUpdate,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    """Administrator-only, audited role changes; users cannot change their own role."""

    require_administrator(principal)

    target = db.find_one(User, {"id": user_id})
    if not target:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="User not found",
        )

    if target.id == principal.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="You cannot change your own role",
        )

    previous = target.role
    target.role = normalise_role_for_storage(payload.role)
    db.add(target)

    log_audit(
        db,
        action="User role changed",
        description=(
            f"{target.name} ({target.email}) role changed from {previous} "
            f"to {target.role} by {principal.name}"
        ),
        user_id=target.id,
        user_name=target.name,
        user_role=target.role,
    )

    db.commit()

    return {
        "message": "Role updated",
        "user_id": target.id,
        "email": target.email,
        "previous_role": previous,
        "role": target.role,
    }


@app.get("/users/me", response_model=UserOut)
def get_me(principal: Principal = CurrentUser, db: Session = DbSession):
    user = db.find_one(User, {"id": principal.id})
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    return user


# ============================================================
# DECISIONS
# ============================================================

@app.get("/decisions")
def get_decisions(principal: Principal = CurrentUser, db: Session = DbSession):
    """Return decisions visible to the caller's role."""
    if principal.is_manager or principal.is_administrator:
        return db.find(Decision, sort=[("id", -1)])
    if principal.role == "reviewer":
        reviewer_users = db.find(User, {"role": "employee"})
        employee_ids = [item.id for item in reviewer_users]
        decisions = db.find(
            Decision,
            {
                "status": "Under Review",
                "user_id": {"$in": employee_ids},
                "$or": [{"reviewer_id": None}, {"reviewer_id": principal.id}],
            },
            sort=[("id", -1)],
        )
        return decisions
    return db.find(
        Decision, {"user_id": principal.id}, sort=[("id", -1)]
    )


@app.get("/decisions/{decision_id}")
def get_decision(decision_id: int, principal: Principal = CurrentUser, db: Session = DbSession):
    return load_decision_for(principal, db, decision_id)


@app.post("/decisions", status_code=status.HTTP_201_CREATED)
def create_decision(
    payload: DecisionCreate,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_employee(principal)

    if not payload.title:
        raise HTTPException(status_code=400, detail="Decision title is required")

    decision = Decision(
        title=payload.title,
        problem=payload.problem,
        reasoning=payload.reasoning,
        category=payload.category,
        user_id=principal.id,
        status="Draft",
    )

    db.add(decision)
    db.commit()

    db.add(
        DecisionHistory(
            action="Decision created",
            description=f"Decision created by {principal.name}",
            decision_id=decision.id,
        )
    )

    log_audit(db, **audit_for(
        principal,
        action="Decision created",
        description=f"Decision '{decision.title}' created",
        decision_id=decision.id,
    ))

    db.commit()

    return decision


@app.put("/decisions/{decision_id}")
def update_decision(
    decision_id: int,
    final_decision: str,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    """Manager only: record the final decision and close the record."""

    require_manager(principal)

    if not final_decision or not final_decision.strip():
        raise HTTPException(
            status_code=400,
            detail="A final decision is required",
        )

    decision = load_decision(db, decision_id)
    old_status = decision.status

    decision.final_decision = final_decision.strip()
    decision.status = "Completed"
    decision.updated_at = datetime.now(timezone.utc)

    db.add(
        DecisionHistory(
            action="Updated",
            description=(
                f"Status changed from {old_status} to Completed. "
                f"Updated by manager {principal.name}"
            ),
            decision_id=decision.id,
        )
    )

    log_audit(db, **audit_for(
        principal,
        action="Decision completed",
        description=(
            f"Status changed from {old_status} to Completed by {principal.name}"
        ),
        decision_id=decision.id,
    ))

    if decision.user_id:
        create_notification(
            db,
            user_id=decision.user_id,
            title="Decision Completed",
            message=(
                f"Your decision '{decision.title}' was completed by "
                f"{principal.name}."
            ),
            notification_type="success",
            decision_id=decision.id,
        )

    db.commit()

    return decision


@app.put("/decisions/{decision_id}/edit")
def edit_decision(
    decision_id: int,
    payload: DecisionEditUpdate,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_manager(principal)

    decision = load_decision(db, decision_id)

    changes: list[str] = []

    if payload.title is not None and payload.title.strip() != decision.title:
        decision.title = payload.title.strip()
        changes.append("title changed")

    if payload.problem is not None and payload.problem != decision.problem:
        decision.problem = payload.problem
        changes.append("problem statement updated")

    if payload.reasoning is not None and payload.reasoning != decision.reasoning:
        decision.reasoning = payload.reasoning
        changes.append("reasoning updated")

    if payload.category is not None and payload.category != decision.category:
        decision.category = payload.category or None
        changes.append("category changed")

    if changes:
        decision.updated_at = datetime.now(timezone.utc)

        db.add(
            DecisionHistory(
                action="Edited",
                description=f"{'; '.join(changes)} by manager {principal.name}",
                decision_id=decision.id,
            )
        )

        log_audit(db, **audit_for(
            principal,
            action="Decision edited",
            description=f"{'; '.join(changes)} by manager {principal.name}",
            decision_id=decision.id,
        ))

    db.commit()

    return decision


@app.put("/decisions/{decision_id}/assign-reviewer")
def assign_reviewer(
    decision_id: int,
    payload: ReviewerAssignment,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_manager(principal)
    decision = load_decision(db, decision_id)
    if decision.status != "Under Review":
        raise HTTPException(
            status_code=400,
            detail="Reviewers can only be assigned while a decision is Under Review",
        )
    reviewer = db.find_one(User, {"id": payload.reviewer_id})
    if not reviewer or normalise_role(reviewer.role) != "reviewer":
        raise HTTPException(status_code=404, detail="Reviewer not found")

    decision.reviewer_id = reviewer.id
    db.add(decision)
    log_audit(
        db,
        action="Reviewer assigned",
        description=(
            f"Reviewer {reviewer.name} assigned to decision #{decision.id} "
            f"by {principal.name}"
        ),
        user_id=principal.id,
        user_name=principal.name,
        user_role=principal.role,
        decision_id=decision.id,
    )
    db.commit()
    return {
        "message": "Reviewer assigned",
        "decision_id": decision.id,
        "reviewer_id": reviewer.id,
        "reviewer_name": reviewer.name,
    }


@app.post("/decisions/{decision_id}/archive")
def archive_decision(
    decision_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_manager(principal)
    decision = load_decision(db, decision_id)
    if decision.status != "Approved":
        raise HTTPException(
            status_code=400,
            detail="Only approved decisions can be archived",
        )
    decision.archived = True
    db.add(decision)
    log_audit(
        db,
        action="Decision archived",
        description=f"Decision '{decision.title}' archived by {principal.name}",
        user_id=principal.id,
        user_name=principal.name,
        user_role=principal.role,
        decision_id=decision.id,
    )
    db.commit()
    return {"message": "Decision archived", "decision_id": decision.id}


@app.delete("/decisions/{decision_id}")
def delete_decision(
    decision_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_manager(principal)

    decision = load_decision(db, decision_id)

    title = decision.title

    decision_documents = db.find(Document, {"decision_id": decision_id})
    for document in decision_documents:
        if document.storage_provider == "supabase" and document.object_path:
            try:
                get_storage_service().delete(document.object_path)
            except StorageError as exc:
                raise HTTPException(
                    status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                    detail="Cloud storage could not remove all decision documents. Try again later.",
                ) from exc

    legacy_document_paths = [
        row.filepath
        for row in decision_documents
        if row.storage_provider != "supabase" and row.filepath
    ]

    # Detach the audit trail instead of deleting it, so the organisation keeps
    # a record that the decision existed.
    db.update_many(
        AuditLog, {"decision_id": decision_id}, {"decision_id": None}
    )

    for model in (
        Notification,
        Alternative,
        Review,
        DecisionHistory,
        Outcome,
        Document,
        Comment,
        Approval,
    ):
        db.delete_many(model, {"decision_id": decision_id})

    db.delete(decision)

    log_audit(db, **audit_for(
        principal,
        action="Decision deleted",
        description=f"Decision '{title}' (ID #{decision_id}) deleted",
        decision_id=None,
    ))

    db.commit()

    for path in legacy_document_paths:
        delete_document_file(path)

    shutil.rmtree(os.path.join(UPLOAD_DIR, str(decision_id)), ignore_errors=True)

    return {"message": "Decision deleted"}


# ============================================================
# DECISION HISTORY / REPLAY
# ============================================================

@app.post("/decisions/{decision_id}/history")
def add_history(
    decision_id: int,
    action: str,
    description: str,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_employee(principal)
    decision = load_decision_for(principal, db, decision_id)

    if not action or not action.strip():
        raise HTTPException(status_code=400, detail="An action is required")

    history = DecisionHistory(
        action=action.strip(),
        description=description,
        decision_id=decision.id,
    )

    db.add(history)
    db.commit()

    return history


@app.get("/decisions/{decision_id}/history")
def get_history(
    decision_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    load_decision_for(principal, db, decision_id)

    return (
        db.find(
            DecisionHistory,
            {"decision_id": decision_id},
            sort=[("id", -1)],
        )
    )


@app.get("/decisions/{decision_id}/replay")
def replay_decision(
    decision_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    decision = load_decision_for(principal, db, decision_id)

    history = (
        db.find(
            DecisionHistory,
            {"decision_id": decision_id},
            sort=[("id", 1)],
        )
    )

    return {
        "decision": decision,
        "history": history,
    }


# ============================================================
# ALTERNATIVES
# ============================================================

@app.post(
    "/decisions/{decision_id}/alternatives",
    response_model=AlternativeOut,
    status_code=status.HTTP_201_CREATED,
)
def create_alternative(
    decision_id: int,
    payload: AlternativeCreate,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_employee(principal)
    decision = load_decision_for(principal, db, decision_id)

    alt = Alternative(
        name=payload.name,
        description=payload.description,
        decision_id=decision.id,
    )

    db.add(alt)
    db.commit()

    db.add(
        DecisionHistory(
            action="Alternative added",
            description=alt.name,
            decision_id=decision.id,
        )
    )

    log_audit(db, **audit_for(
        principal,
        action="Alternative added",
        description=f"Alternative '{alt.name}' added to decision #{decision.id}",
        decision_id=decision.id,
    ))

    db.commit()

    return alt


@app.get(
    "/decisions/{decision_id}/alternatives",
    response_model=list[AlternativeOut],
)
def get_alternatives(
    decision_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    load_decision_for(principal, db, decision_id)

    return (
        db.find(
            Alternative,
            {"decision_id": decision_id},
            sort=[("id", 1)],
        )
    )


@app.delete("/alternatives/{alternative_id}")
def delete_alternative(
    alternative_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_employee(principal)
    alt = db.find_one(Alternative, {"id": alternative_id})

    if not alt:
        raise HTTPException(status_code=404, detail="Alternative not found")

    load_decision_for(principal, db, alt.decision_id)

    alt_name = alt.name
    decision_id = alt.decision_id

    db.delete(alt)

    log_audit(db, **audit_for(
        principal,
        action="Alternative deleted",
        description=(
            f"Alternative '{alt_name}' deleted from decision #{decision_id}"
        ),
        decision_id=decision_id,
    ))

    db.commit()

    return {"message": "Alternative deleted"}


# ============================================================
# REVIEWS
# ============================================================

@app.post(
    "/decisions/{decision_id}/reviews",
    response_model=ReviewOut,
    status_code=status.HTTP_201_CREATED,
)
def create_review(
    decision_id: int,
    payload: ReviewCreate,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_reviewer(principal)
    decision = load_decision_for(principal, db, decision_id)
    if decision.status != "Under Review":
        raise HTTPException(status_code=400, detail="Decision is not awaiting review")

    review = Review(
        comment=payload.comment,
        status="Pending",
        decision_id=decision.id,
        reviewer_id=principal.id,
    )

    db.add(review)
    db.commit()

    log_audit(db, **audit_for(
        principal,
        action="Review added",
        description=f"Review added to decision #{decision.id}",
        decision_id=decision.id,
    ))
    db.commit()

    return review


@app.get("/review-queue")
def get_review_queue(
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_reviewer(principal)
    employee_ids = [
        item.id for item in db.find(User, {"role": "employee"})
    ]
    decisions = db.find(
        Decision,
        {
            "status": "Under Review",
            "user_id": {"$in": employee_ids},
            "$or": [{"reviewer_id": None}, {"reviewer_id": principal.id}],
        },
        sort=[("created_at", -1), ("id", -1)],
    )
    reviewed_count = db.count(Review, {"reviewer_id": principal.id})
    changes_requested_count = db.count(
        Review,
        {"reviewer_id": principal.id, "status": "Request Changes"},
    )
    return {
        "decisions": decisions,
        "pending_count": len(decisions),
        "reviewed_count": reviewed_count,
        "changes_requested_count": changes_requested_count,
    }


@app.post("/decisions/{decision_id}/review")
def submit_review_verdict(
    decision_id: int,
    payload: ReviewVerdict,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_reviewer(principal)
    decision = load_decision_for(principal, db, decision_id)
    if decision.status != "Under Review":
        raise HTTPException(
            status_code=400, detail="Decision is not awaiting review"
        )

    approved = payload.verdict == "approve review"
    review_status = "Approve Review" if approved else "Request Changes"
    decision.status = "Pending Approval" if approved else "Changes Requested"
    review = Review(
        comment=payload.comment or "",
        status=review_status,
        decision_id=decision.id,
        reviewer_id=principal.id,
    )
    db.add(review)
    db.add(decision)

    if not approved:
        db.update_many(
            Approval,
            {"decision_id": decision.id, "status": "Pending"},
            {"status": "Changes Requested"},
        )

    db.add(
        DecisionHistory(
            action=review_status,
            description=(
                f"Review submitted by {principal.name}"
                + (f": {payload.comment}" if payload.comment else "")
            ),
            decision_id=decision.id,
        )
    )
    log_audit(
        db,
        action="Decision review submitted",
        description=f"{review_status} for decision '{decision.title}'",
        user_id=principal.id,
        user_name=principal.name,
        user_role=principal.role,
        decision_id=decision.id,
    )
    if decision.user_id:
        create_notification(
            db,
            user_id=decision.user_id,
            title="Decision review completed",
            message=(
                f"Your decision '{decision.title}' was reviewed: {review_status}."
            ),
            notification_type="approval" if approved else "rejection",
            decision_id=decision.id,
        )
    db.commit()
    return {
        "message": "Review verdict recorded",
        "decision_id": decision.id,
        "review_status": review_status,
        "decision_status": decision.status,
    }


@app.get(
    "/decisions/{decision_id}/reviews",
    response_model=list[ReviewOut],
)
def get_reviews(
    decision_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    load_decision_for(principal, db, decision_id)

    return (
        db.find(Review, {"decision_id": decision_id}, sort=[("id", 1)])
    )


# ============================================================
# OUTCOMES
# ============================================================

@app.post(
    "/decisions/{decision_id}/outcome",
    response_model=OutcomeOut,
)
def create_outcome(
    decision_id: int,
    payload: OutcomeCreate,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    """Record (or update) the outcome of a decision."""

    require_employee(principal)
    decision = load_decision_for(principal, db, decision_id)

    outcome = (
        db.find_one(Outcome, {"decision_id": decision_id})
    )

    created = outcome is None

    if outcome is None:
        outcome = Outcome(decision_id=decision.id)
        db.add(outcome)

    outcome.expected_outcome = payload.expected_outcome
    outcome.actual_outcome = payload.actual_outcome
    outcome.result = payload.result

    db.add(
        DecisionHistory(
            action="Outcome recorded" if created else "Outcome updated",
            description=(
                f"Outcome recorded by {principal.name}"
                + (f": {payload.result}" if payload.result else "")
            ),
            decision_id=decision.id,
        )
    )

    log_audit(db, **audit_for(
        principal,
        action="Outcome recorded" if created else "Outcome updated",
        description=(
            f"Outcome {'recorded' if created else 'updated'} for "
            f"decision #{decision.id}"
        ),
        decision_id=decision.id,
    ))

    db.commit()

    return outcome


@app.get(
    "/decisions/{decision_id}/outcome",
    response_model=OutcomeOut,
)
def get_outcome(
    decision_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    load_decision_for(principal, db, decision_id)

    outcome = (
        db.find_one(Outcome, {"decision_id": decision_id})
    )

    if not outcome:
        raise HTTPException(status_code=404, detail="No outcome recorded yet")

    return outcome


# ============================================================
# COMMENTS
# DISCUSSION MODULE
# ============================================================

@app.post(
    "/decisions/{decision_id}/comments",
    response_model=CommentOut,
    status_code=status.HTTP_201_CREATED,
)
def create_comment(
    decision_id: int,
    payload: CommentCreate,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_discussion_role(principal)
    decision = load_decision_for(principal, db, decision_id)

    comment = Comment(
        content=payload.content,
        is_meeting_note=bool(payload.is_meeting_note),
        decision_id=decision.id,
        user_id=principal.id,
    )

    db.add(comment)

    log_audit(db, **audit_for(
        principal,
        action="Comment added",
        description=(
            f"Comment posted on decision #{decision.id}: "
            f"{comment.content[:60]}"
        ),
        decision_id=decision.id,
    ))

    db.commit()

    return comment


@app.get(
    "/decisions/{decision_id}/comments",
    response_model=list[CommentOut],
)
def get_comments(
    decision_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    load_decision_for(principal, db, decision_id)

    return (
        db.find(
            Comment,
            {"decision_id": decision_id},
            sort=[("created_at", 1), ("id", 1)],
        )
    )


# ============================================================
# GLOBAL DISCUSSIONS
#
# MANAGER:   sees everyone's discussions
# EMPLOYEE:  sees only their own discussions
# ============================================================

@app.get("/discussions")
def get_all_discussions(principal: Principal = CurrentUser, db: Session = DbSession):
    require_discussion_role(principal)
    if principal.is_manager:
        filters: dict[str, Any] = {}
    else:
        if principal.role == "reviewer":
            employee_ids = [
                item.id for item in db.find(User, {"role": "employee"})
            ]
            decision_filter = {
                "status": "Under Review",
                "user_id": {"$in": employee_ids},
                "$or": [{"reviewer_id": None}, {"reviewer_id": principal.id}],
            }
        else:
            decision_filter = {"user_id": principal.id}
        decision_ids = [
            item.id for item in db.find(Decision, decision_filter)
        ]
        filters = {"decision_id": {"$in": decision_ids}}
    comments = db.find(
        Comment, filters, sort=[("created_at", -1), ("id", -1)]
    )
    decision_ids = {item.decision_id for item in comments}
    user_ids = {item.user_id for item in comments if item.user_id is not None}
    decisions = {
        item.id: item
        for item in db.find(Decision, {"id": {"$in": list(decision_ids)}})
    }
    users = {
        item.id: item
        for item in db.find(User, {"id": {"$in": list(user_ids)}})
    }

    return [
        {
            "id": comment.id,
            "content": comment.content,
            "is_meeting_note": bool(comment.is_meeting_note),
            "created_at": comment.created_at,
            "decision_id": comment.decision_id,
            "decision_title": (
                decisions[comment.decision_id].title
                if comment.decision_id in decisions
                else f"Decision #{comment.decision_id}"
            ),
            "user_id": comment.user_id,
            "user_name": (
                users[comment.user_id].name
                if comment.user_id in users
                else "Unknown User"
            ),
            "user_role": (
                users[comment.user_id].role
                if comment.user_id in users
                else "Employee"
            ),
        }
        for comment in comments
    ]


# ============================================================
# DOCUMENTS
# ============================================================

@app.post(
    "/decisions/{decision_id}/documents",
    response_model=DocumentOut,
    status_code=status.HTTP_201_CREATED,
)
def upload_document(
    decision_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
    file: UploadFile = File(...),
):
    require_employee(principal)
    decision = load_decision_for(principal, db, decision_id)

    if not file.filename:
        raise HTTPException(status_code=400, detail="No file selected")

    filename = safe_filename(file.filename)
    validate_upload(filename)

    try:
        content = file.file.read(MAX_UPLOAD_BYTES + 1)
    finally:
        file.file.close()

    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"File exceeds the maximum upload size of {MAX_UPLOAD_BYTES / (1024 * 1024):g} MB",
        )

    try:
        content_type = validate_document_content(filename, content, MAX_UPLOAD_BYTES)
    except OverflowError as exc:
        raise HTTPException(
            status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=str(exc),
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    object_path = f"decisions/{decision.id}/{uuid.uuid4().hex}_{filename}"
    try:
        storage = get_storage_service()
        storage.upload(object_path, content, content_type)
    except StorageNotConfiguredError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Cloud document storage is not configured. Set the Supabase environment variables.",
        ) from exc
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Cloud storage is temporarily unavailable. Please try again.",
        ) from exc

    doc = Document(
        filename=filename,
        original_filename=filename,
        filepath="",
        storage_provider="supabase",
        bucket_name=storage.bucket_name,
        object_path=object_path,
        file_size=len(content),
        content_type=content_type,
        decision_id=decision.id,
        uploaded_by=principal.id,
    )

    try:
        db.add(doc)
        doc.document_id = doc.id
        db.add(
            DecisionHistory(
                action="Document uploaded",
                description=filename,
                decision_id=decision.id,
            )
        )
        log_audit(db, **audit_for(
            principal,
            action="Document uploaded",
            description=f"File '{filename}' uploaded to decision #{decision.id}",
            decision_id=decision.id,
        ))
        db.commit()
    except Exception as exc:  # noqa: BLE001 - compensate across the Mongo/Storage boundary
        try:
            db.delete(doc)
            db.commit()
            storage.delete(object_path)
        except Exception as cleanup_exc:  # noqa: BLE001 - leave a recoverable cloud object
            print(
                "[storage] metadata failure cleanup incomplete "
                f"for decision #{decision.id} ({type(cleanup_exc).__name__})",
                flush=True,
            )
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="The document was uploaded but its metadata could not be saved. Cleanup was attempted; contact an administrator if it remains unavailable.",
        ) from exc

    return doc


@app.get(
    "/decisions/{decision_id}/documents",
    response_model=list[DocumentOut],
)
def get_documents(
    decision_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    load_decision_for(principal, db, decision_id)

    return db.find(
        Document, {"decision_id": decision_id}, sort=[("id", -1)]
    )


@app.get("/documents/{document_id}/download")
def download_document(
    document_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    doc = db.find_one(Document, {"id": document_id})

    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    if not can_read_document(principal, doc, db):
        raise HTTPException(status_code=403, detail="Access denied")

    log_audit(db, **audit_for(
        principal,
        action="Document downloaded",
        description=f"Document '{doc.filename}' (ID #{doc.id}) downloaded",
        decision_id=doc.decision_id,
    ))
    db.commit()

    if doc.storage_provider == "supabase" and doc.object_path:
        try:
            signed_url = get_storage_service().create_signed_url(
                doc.object_path,
                download_filename=doc.original_filename or doc.filename,
            )
        except StorageNotConfiguredError as exc:
            raise HTTPException(status_code=503, detail="Cloud document storage is not configured.") from exc
        except StorageError as exc:
            raise HTTPException(status_code=503, detail="Cloud storage is temporarily unavailable.") from exc
        return RedirectResponse(signed_url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)

    try:
        path = resolve_document_path(doc.filepath)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail="Legacy document file was not found on the server.") from exc

    return FileResponse(path, filename=doc.original_filename or doc.filename)


@app.get("/documents/{document_id}/access")
def get_document_access(
    document_id: int,
    download: bool = Query(default=False),
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    doc = db.find_one(Document, {"id": document_id})
    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")
    if not can_read_document(principal, doc, db):
        raise HTTPException(status_code=403, detail="Access denied")
    if doc.storage_provider != "supabase" or not doc.object_path:
        return {"storage_provider": "local-legacy", "download_endpoint": f"/documents/{doc.id}/download"}

    try:
        signed_url = get_storage_service().create_signed_url(
            doc.object_path,
            download_filename=(doc.original_filename or doc.filename) if download else None,
        )
    except StorageNotConfiguredError as exc:
        raise HTTPException(status_code=503, detail="Cloud document storage is not configured.") from exc
    except StorageError as exc:
        raise HTTPException(status_code=503, detail="Cloud storage is temporarily unavailable.") from exc

    return {
        "storage_provider": "supabase",
        "signed_url": signed_url,
        "expires_in": SIGNED_URL_TTL_SECONDS,
    }


@app.delete("/documents/{document_id}")
def delete_document(
    document_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_employee(principal)
    doc = db.find_one(Document, {"id": document_id})

    if not doc:
        raise HTTPException(status_code=404, detail="Document not found")

    load_decision_for(principal, db, doc.decision_id)

    stored_path = doc.filepath
    filename = doc.filename
    decision_id = doc.decision_id

    if doc.storage_provider == "supabase" and doc.object_path:
        try:
            get_storage_service().delete(doc.object_path)
        except StorageNotConfiguredError as exc:
            raise HTTPException(status_code=503, detail="Cloud document storage is not configured.") from exc
        except StorageError as exc:
            raise HTTPException(status_code=503, detail="Cloud storage could not delete this document. Try again later.") from exc

    db.delete(doc)

    log_audit(db, **audit_for(
        principal,
        action="Document deleted",
        description=f"File '{filename}' deleted from decision #{decision_id}",
        decision_id=decision_id,
    ))

    db.commit()

    if doc.storage_provider != "supabase":
        delete_document_file(stored_path)

    return {"message": "Document deleted"}


# ============================================================
# KNOWLEDGE REPOSITORY - ALL ACCESSIBLE DOCUMENTS
# ============================================================

@app.get("/documents")
def get_all_documents(principal: Principal = CurrentUser, db: Session = DbSession):
    if principal.is_manager or principal.is_administrator:
        filters = {}
    else:
        decisions = db.find(Decision, {"user_id": principal.id})
        if principal.role == "reviewer":
            decisions = [
                decision
                for decision in db.find(Decision, {"status": "Under Review"})
                if decision.reviewer_id in (None, principal.id)
                and decision.user_id is not None
                and (owner := db.find_one(User, {"id": decision.user_id})) is not None
                and normalise_role(owner.role) == "employee"
            ]
        filters = {"decision_id": {"$in": [item.id for item in decisions]}}
    documents = db.find(
        Document,
        filters,
        sort=[("uploaded_at", -1), ("id", -1)],
    )
    decision_ids = {item.decision_id for item in documents}
    uploader_ids = {
        item.uploaded_by for item in documents if item.uploaded_by is not None
    }
    decisions = {
        item.id: item
        for item in db.find(Decision, {"id": {"$in": list(decision_ids)}})
    }
    owner_ids = {
        item.user_id
        for item in decisions.values()
        if item.user_id is not None
    }
    users = {
        item.id: item
        for item in db.find(
            User, {"id": {"$in": list(uploader_ids | owner_ids)}}
        )
    }
    return [
        {
            "id": doc.id,
            "filename": doc.original_filename or doc.filename,
            "original_filename": doc.original_filename or doc.filename,
            "filepath": doc.filepath if doc.storage_provider != "supabase" else "",
            "decision_id": doc.decision_id,
            "document_id": doc.document_id or doc.id,
            "storage_provider": doc.storage_provider,
            "bucket_name": doc.bucket_name,
            "decision_title": (
                decisions[doc.decision_id].title
                if doc.decision_id in decisions
                else f"Decision #{doc.decision_id}"
            ),
            "uploaded_by": doc.uploaded_by,
            "uploader_name": (
                users[doc.uploaded_by].name
                if doc.uploaded_by in users
                else (
                    users[decisions[doc.decision_id].user_id].name
                    if doc.decision_id in decisions
                    and decisions[doc.decision_id].user_id in users
                    else "System User"
                )
            ),
            "uploaded_at": doc.uploaded_at,
            "file_size": doc.file_size,
            "content_type": doc.content_type,
        }
        for doc in documents
    ]


@app.get("/storage/summary")
def get_storage_summary(
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    if principal.is_manager or principal.is_administrator:
        decisions = db.find(Decision)
    elif principal.role == "reviewer":
        decisions = [
            decision
            for decision in db.find(Decision, {"status": "Under Review"})
            if decision.reviewer_id in (None, principal.id)
            and decision.user_id is not None
            and (owner := db.find_one(User, {"id": decision.user_id})) is not None
            and normalise_role(owner.role) == "employee"
        ]
    else:
        decisions = db.find(Decision, {"user_id": principal.id})

    decision_ids = [decision.id for decision in decisions]
    documents = (
        db.find(Document, {"decision_id": {"$in": decision_ids}})
        if decision_ids
        else []
    )
    cloud_documents = [doc for doc in documents if doc.storage_provider == "supabase"]

    try:
        cloud_status = get_storage_service().check_health()
    except StorageNotConfiguredError:
        cloud_status = "not_configured"
    except StorageError:
        cloud_status = "unavailable"

    return {
        "storage_provider": "Supabase",
        "storage_mode": "Cloud Object Storage",
        "bucket_name": (os.getenv("SUPABASE_STORAGE_BUCKET") or DEFAULT_STORAGE_BUCKET).strip(),
        "document_count": len(cloud_documents),
        "total_file_size": sum(doc.file_size or 0 for doc in cloud_documents),
        "cloud_upload_status": cloud_status,
        "decisions_with_cloud_attachments": len(
            {doc.decision_id for doc in cloud_documents}
        ),
    }


# ============================================================
# MILESTONE 3
# APPROVAL WORKFLOW
# ============================================================

# ------------------------------------------------------------
# EMPLOYEE: SUBMIT DECISION FOR APPROVAL
# ------------------------------------------------------------

@app.post("/decisions/{decision_id}/submit-approval")
def submit_for_approval(
    decision_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_employee(principal)
    decision = load_decision(db, decision_id)

    if decision.user_id != principal.id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Only the decision creator can submit this decision",
        )

    if decision.status not in ["Draft", "Rejected", "Changes Requested"]:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=(
                f"Decision cannot be submitted from status '{decision.status}'"
            ),
        )

    existing = db.find_one(
        Approval, {"decision_id": decision_id, "status": "Pending"}
    )

    if existing:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="This decision is already waiting for approval",
        )

    approval = Approval(
        decision_id=decision_id,
        requested_by=principal.id,
        status="Pending",
        comments=None,
    )

    db.add(approval)

    previous_status = decision.status
    decision.status = "Under Review"

    db.add(
        DecisionHistory(
            action="Submitted for approval",
            description=(
                f"Decision submitted for manager approval by {principal.name}"
                + (f" (previous status: {previous_status})" if previous_status != "Draft" else "")
            ),
            decision_id=decision_id,
        )
    )

    managers = db.find(User, {"role": "manager"})

    for manager in managers:
        create_notification(
            db,
            user_id=manager.id,
            title="New Approval Request",
            message=(
                f"{principal.name} submitted '{decision.title}' for approval."
            ),
            notification_type="approval",
            decision_id=decision.id,
        )

    log_audit(db, **audit_for(
        principal,
        action="Decision submitted for approval",
        description=(
            f"Decision '{decision.title}' submitted for manager approval "
            f"by {principal.name}"
        ),
        decision_id=decision.id,
    ))

    db.commit()

    return {
        "message": "Decision submitted for approval",
        "approval_id": approval.id,
        "decision_id": decision_id,
        "status": approval.status,
        "decision_status": decision.status,
    }


# ------------------------------------------------------------
# GET LATEST APPROVAL FOR ONE DECISION
# ------------------------------------------------------------

@app.get("/decisions/{decision_id}/approval")
def get_decision_approval(
    decision_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    load_decision_for(principal, db, decision_id)

    approval = db.find_one(
        Approval, {"decision_id": decision_id}, sort=[("id", -1)]
    )

    if not approval:
        return {
            "message": "No approval request found",
            "approval": None,
        }

    return {
        "id": approval.id,
        "decision_id": approval.decision_id,
        "requested_by": approval.requested_by,
        "reviewed_by": approval.reviewed_by,
        "status": approval.status,
        "comments": approval.comments,
        "created_at": approval.created_at,
        "reviewed_at": approval.reviewed_at,
    }


# ------------------------------------------------------------
# MANAGER: VIEW APPROVALS
# ------------------------------------------------------------

@app.get("/approvals")
def get_approvals(
    status_filter: str = Query(default="Pending", alias="status"),
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    """
    List approval requests.

    `status` accepts Pending, Approved, Rejected or All.

    Managers only see requests whose decisions have completed reviewer review;
    Under Review submissions are handled in the separate reviewer queue.
    """

    requested = (status_filter or "Pending").strip()
    require_manager(principal)

    filters: dict[str, Any] = {}
    if requested.lower() != "all":
        filters["status"] = requested
    approvals = db.find(
        Approval,
        filters,
        sort=[("created_at", -1), ("id", -1)],
    )
    decision_ids = {item.decision_id for item in approvals}
    requester_ids = {item.requested_by for item in approvals}
    decisions = {
        item.id: item
        for item in db.find(Decision, {"id": {"$in": list(decision_ids)}})
    }
    requesters = {
        item.id: item
        for item in db.find(User, {"id": {"$in": list(requester_ids)}})
    }

    return [
        {
            "id": approval.id,
            "decision_id": decisions[approval.decision_id].id,
            "decision_title": decisions[approval.decision_id].title,
            "decision_problem": decisions[approval.decision_id].problem,
            "decision_reasoning": decisions[approval.decision_id].reasoning,
            "decision_category": decisions[approval.decision_id].category or "General",
            "decision_status": decisions[approval.decision_id].status,
            "requested_by": requesters[approval.requested_by].id,
            "employee_name": requesters[approval.requested_by].name,
            "employee_email": requesters[approval.requested_by].email,
            "status": approval.status,
            "comments": approval.comments,
            "created_at": approval.created_at,
            "reviewed_at": approval.reviewed_at,
            "reviewed_by": approval.reviewed_by,
        }
        for approval in approvals
        if approval.decision_id in decisions
        and approval.requested_by in requesters
        and (
            approval.status != "Pending"
            or decisions[approval.decision_id].status == "Pending Approval"
        )
    ]


# ------------------------------------------------------------
# MANAGER: APPROVE DECISION
# ------------------------------------------------------------

@app.put("/approvals/{approval_id}/approve")
def approve_decision(
    approval_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
    payload: Optional[ApprovalDecision] = None,
):
    require_manager(principal)

    approval = db.find_one(Approval, {"id": approval_id})

    if not approval:
        raise HTTPException(status_code=404, detail="Approval request not found")

    if approval.status != "Pending":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Approval is already {approval.status}",
        )

    decision = load_decision(db, approval.decision_id)
    if decision.status != "Pending Approval":
        raise HTTPException(
            status_code=400,
            detail="Decision must complete reviewer approval before manager sign-off",
        )

    comments = payload.comments if payload else None

    approval.status = "Approved"
    approval.reviewed_by = principal.id
    approval.comments = comments
    approval.reviewed_at = datetime.now(timezone.utc)

    decision.status = "Approved"
    decision.updated_at = datetime.now(timezone.utc)

    db.add(
        DecisionHistory(
            action="Decision approved",
            description=f"Decision approved by manager {principal.name}",
            decision_id=decision.id,
        )
    )

    if decision.user_id:
        create_notification(
            db,
            user_id=decision.user_id,
            title="Decision Approved",
            message=(
                f"Your decision '{decision.title}' has been approved by "
                f"manager {principal.name}."
            ),
            notification_type="success",
            decision_id=decision.id,
        )

    log_audit(db, **audit_for(
        principal,
        action="Decision approved",
        description=f"Decision '{decision.title}' approved by manager {principal.name}",
        decision_id=decision.id,
    ))

    db.commit()

    return {
        "message": "Decision approved successfully",
        "approval_id": approval.id,
        "decision_id": decision.id,
        "approval_status": approval.status,
        "decision_status": decision.status,
        "reviewed_by": principal.name,
    }


# ------------------------------------------------------------
# MANAGER: REJECT DECISION
# ------------------------------------------------------------

@app.put("/approvals/{approval_id}/reject")
def reject_decision(
    approval_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
    payload: Optional[ApprovalDecision] = None,
):
    require_manager(principal)

    approval = db.find_one(Approval, {"id": approval_id})

    if not approval:
        raise HTTPException(status_code=404, detail="Approval request not found")

    if approval.status != "Pending":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Approval is already {approval.status}",
        )

    rejection_reason = (payload.comments if payload else None)

    if not rejection_reason:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="A rejection reason is required",
        )

    decision = load_decision(db, approval.decision_id)
    if decision.status != "Pending Approval":
        raise HTTPException(
            status_code=400,
            detail="Decision must complete reviewer approval before manager sign-off",
        )

    approval.status = "Rejected"
    approval.reviewed_by = principal.id
    approval.comments = rejection_reason
    approval.reviewed_at = datetime.now(timezone.utc)

    decision.status = "Rejected"
    decision.updated_at = datetime.now(timezone.utc)

    db.add(
        DecisionHistory(
            action="Decision rejected",
            description=(
                f"Decision rejected by manager {principal.name}. "
                f"Reason: {rejection_reason}"
            ),
            decision_id=decision.id,
        )
    )

    if decision.user_id:
        create_notification(
            db,
            user_id=decision.user_id,
            title="Decision Rejected",
            message=(
                f"Your decision '{decision.title}' was rejected by manager "
                f"{principal.name}. Reason: {rejection_reason}"
            ),
            notification_type="error",
            decision_id=decision.id,
        )

    log_audit(db, **audit_for(
        principal,
        action="Decision rejected",
        description=(
            f"Decision '{decision.title}' rejected by manager "
            f"{principal.name}. Reason: {rejection_reason}"
        ),
        decision_id=decision.id,
    ))

    db.commit()

    return {
        "message": "Decision rejected",
        "approval_id": approval.id,
        "decision_id": decision.id,
        "approval_status": approval.status,
        "decision_status": decision.status,
        "reviewed_by": principal.name,
        "comments": approval.comments,
    }


@app.post("/decisions/{decision_id}/approve")
def approve_decision_by_decision(
    decision_id: int,
    payload: Optional[ApprovalDecision] = None,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_manager(principal)
    approval = db.find_one(
        Approval, {"decision_id": decision_id, "status": "Pending"}
    )
    if not approval:
        raise HTTPException(status_code=404, detail="Pending approval not found")
    return approve_decision(
        approval_id=approval.id,
        principal=principal,
        db=db,
        payload=payload,
    )


@app.post("/decisions/{decision_id}/reject")
def reject_decision_by_decision(
    decision_id: int,
    payload: Optional[ApprovalDecision] = None,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    require_manager(principal)
    approval = db.find_one(
        Approval, {"decision_id": decision_id, "status": "Pending"}
    )
    if not approval:
        raise HTTPException(status_code=404, detail="Pending approval not found")
    return reject_decision(
        approval_id=approval.id,
        principal=principal,
        db=db,
        payload=payload,
    )


# ============================================================
# MILESTONE 3 - NOTIFICATIONS
# ============================================================

def _notification_payload(notification: Notification) -> dict[str, Any]:
    return {
        "id": notification.id,
        "user_id": notification.user_id,
        "decision_id": notification.decision_id,
        "title": notification.title,
        "message": notification.message,
        "notification_type": notification.notification_type,
        "is_read": 1 if notification.is_read else 0,
        "created_at": notification.created_at,
    }


@app.get("/notifications")
def get_notifications(
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    notifications = db.find(
        Notification,
        {"user_id": principal.id},
        sort=[("created_at", -1), ("id", -1)],
        limit=100,
    )

    return [_notification_payload(item) for item in notifications]


@app.get("/notifications/unread-count")
def get_unread_notification_count(
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    count = db.count(
        Notification,
        {"user_id": principal.id, "is_read": False},
    )

    return {"count": count}


@app.put("/notifications/{notification_id}/read")
def mark_notification_read(
    notification_id: int,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    notification = db.find_one(Notification, {"id": notification_id})

    if not notification:
        raise HTTPException(status_code=404, detail="Notification not found")

    if notification.user_id != principal.id:
        raise HTTPException(status_code=403, detail="Access denied")

    notification.is_read = True
    db.commit()

    return {"message": "Notification marked as read"}


@app.put("/notifications/read-all")
def mark_all_notifications_read(
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    count = db.update_many(
        Notification,
        {"user_id": principal.id, "is_read": False},
        {"is_read": True},
    )

    db.commit()

    return {
        "message": "All notifications marked as read",
        "count": count,
    }


@app.post("/notifications/test")
def create_test_notification(
    target_user_id: int = Query(alias="target_user_id"),
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    """
    Manager only: send a test notification to a user.

    The recipient is named explicitly as `target_user_id` so it can never be
    confused with the caller's own identity.
    """

    require_manager(principal)

    user = db.find_one(User, {"id": target_user_id})

    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    notification = create_notification(
        db,
        user_id=user.id,
        title="Test Notification",
        message=(
            "This is a test notification from the Expert Decision "
            "Replay Platform."
        ),
        notification_type="info",
        decision_id=None,
    )

    db.commit()

    return {
        "message": "Test notification created",
        "notification_id": notification.id,
        "user_id": user.id,
    }


# ============================================================
# MILESTONE 3 - MANAGER TEAMS
# ============================================================

@app.get("/teams")
def get_teams(principal: Principal = CurrentUser, db: Session = DbSession):
    """Manager endpoint: team members, roles and decision activity."""

    require_manager(principal)

    all_users = db.find(User, sort=[("id", 1)])

    decisions_by_user = {}

    for decision in db.find(Decision, sort=[("id", -1)]):
        decisions_by_user.setdefault(decision.user_id, []).append(decision)

    return [
        {
            "id": member.id,
            "name": member.name,
            "email": member.email,
            "role": member.role,
            "joined_at": member.created_at,
            "decisions_count": len(decisions_by_user.get(member.id, [])),
            "decisions": [
                {
                    "id": decision.id,
                    "title": decision.title,
                    "status": decision.status,
                    "category": decision.category or "General",
                }
                for decision in decisions_by_user.get(member.id, [])[:5]
            ],
        }
        for member in all_users
    ]


# ============================================================
# MILESTONE 3 - ANALYTICS
# ============================================================

@app.get("/analytics")
def get_analytics(principal: Principal = CurrentUser, db: Session = DbSession):
    """
    Manager: organization-wide intelligence.
    Employee: own decision performance.
    """

    if principal.is_manager:
        decisions = db.find(Decision)
        total_employees = db.count(
            User,
            {"role": {"$nin": ["manager", "admin", "administrator", "superadmin"]}},
        )
        total_discussions = db.count(Comment)
        total_documents = db.count(Document)
        approvals = db.find(Approval)
        is_manager = True
    elif principal.role == "administrator":
        decisions = db.find(Decision)
        total_employees = db.count(User, {"role": {"$ne": "administrator"}})
        total_discussions = db.count(Comment)
        total_documents = db.count(Document)
        approvals = db.find(Approval)
        is_manager = True
    elif principal.role == "reviewer":
        decisions = db.find(Decision, {"status": "Under Review"})
        total_employees = 0
        total_discussions = db.count(Comment, {"user_id": principal.id})
        total_documents = 0
        approvals = []
        is_manager = False
    else:
        decisions = db.find(Decision, {"user_id": principal.id})
        total_employees = 1
        total_discussions = db.count(Comment, {"user_id": principal.id})

        decision_ids = [decision.id for decision in decisions]
        total_documents = db.count(
            Document, {"decision_id": {"$in": decision_ids}}
        ) if decision_ids else 0
        approvals = db.find(Approval, {"requested_by": principal.id})
        is_manager = False

    categories: dict[str, int] = {}
    for decision in decisions:
        categories[decision.category or "General"] = (
            categories.get(decision.category or "General", 0) + 1
        )

    def count_status(name: str) -> int:
        return sum(1 for decision in decisions if decision.status == name)

    return {
        "scope": "organization" if is_manager else "personal",
        "is_manager": is_manager,
        "total_decisions": len(decisions),
        "draft_count": count_status("Draft"),
        "under_review_count": count_status("Under Review"),
        "approved_count": count_status("Approved"),
        "rejected_count": count_status("Rejected"),
        "completed_count": count_status("Completed"),
        "total_employees": total_employees,
        "total_discussions": total_discussions,
        "total_documents": total_documents,
        "categories": categories,
        "approval_stats": {
            "pending": sum(1 for a in approvals if a.status == "Pending"),
            "approved": sum(1 for a in approvals if a.status == "Approved"),
            "rejected": sum(1 for a in approvals if a.status == "Rejected"),
            "total": len(approvals),
        },
    }


# ============================================================
# MILESTONE 3 - AUDIT LOGS
# ============================================================

@app.get("/audit-logs")
def get_audit_logs(
    action: Optional[str] = None,
    user_filter: Optional[str] = None,
    search: Optional[str] = None,
    principal: Principal = CurrentUser,
    db: Session = DbSession,
):
    """System-wide activity and access history is administrator-only."""
    require_administrator(principal)

    filters: list[dict[str, Any]] = []

    if action and action != "All Actions":
        filters.append(
            {
                "action": {
                    "$regex": re.escape(action.strip()),
                    "$options": "i",
                }
            }
        )

    if user_filter and user_filter != "All Users":
        filters.append(
            {
                "user_name": {
                    "$regex": re.escape(user_filter.strip()),
                    "$options": "i",
                }
            }
        )

    if search and search.strip():
        term = search.strip()
        search_match = [
            {"description": {"$regex": re.escape(term), "$options": "i"}},
            {"action": {"$regex": re.escape(term), "$options": "i"}},
            {"user_name": {"$regex": re.escape(term), "$options": "i"}},
        ]

        if term.isdigit():
            search_match.append({"decision_id": int(term)})

        filters.append({"$or": search_match})

    query_filter = {"$and": filters} if filters else {}
    logs = db.find(
        AuditLog,
        query_filter,
        sort=[("timestamp", -1), ("id", -1)],
        limit=150,
    )

    return [
        {
            "id": log.id,
            "user_id": log.user_id,
            "user_name": log.user_name or "System",
            "user_role": log.user_role or "System",
            "action": log.action,
            "decision_id": log.decision_id,
            "description": log.description,
            "timestamp": log.timestamp,
        }
        for log in logs
    ]