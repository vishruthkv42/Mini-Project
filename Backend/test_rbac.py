import os
from unittest.mock import patch

import pytest
from fastapi import HTTPException

os.environ.setdefault("MONGODB_URL", "mongodb://test.invalid/decision_platform")
os.environ.setdefault("DATABASE_NAME", "decision_platform")

from main import (  # noqa: E402
    Principal,
    approve_decision_by_decision,
    create_decision,
    get_audit_logs,
    get_reviewers,
    get_users,
    get_me,
    login_user,
    register_user,
    submit_review_verdict,
    get_repository_taxonomy,
    get_public_system_settings,
    get_principal,
    update_repository_taxonomy,
    update_system_settings,
)
from models import KnowledgeRepositoryConfig, User  # noqa: E402
from schemas import (  # noqa: E402
    DecisionCreate,
    RepositoryTaxonomyUpdate,
    ReviewVerdict,
    SystemSettingsUpdate,
    UserCreate,
    UserLogin,
)
from security import hash_password  # noqa: E402
from tokens import create_access_token, decode_access_token  # noqa: E402


class MemorySession:
    def __init__(self):
        self.documents = []
        self.next_id = 1

    def find_one(self, model, filters):
        return next(
            (
                document
                for document in self.documents
                if isinstance(document, model)
                and all(getattr(document, key) == value for key, value in filters.items())
            ),
            None,
        )

    def add(self, document):
        if document.id is None:
            document.id = self.next_id
            self.next_id += 1
        if document not in self.documents:
            self.documents.append(document)

    def commit(self):
        return None

    def close(self):
        return None


def principal_for(role):
    return Principal(
        User(id=1, name="Test User", email="test@example.test", role=role)
    )


def test_registration_login_and_me_preserve_the_selected_role(monkeypatch):
    monkeypatch.setenv("ALLOW_ROLE_ESCALATION_ON_REGISTER", "true")
    db = MemorySession()
    registered = register_user(
        UserCreate(
            name="Test User",
            email="test@example.com",
            password="secure-password",
            role="Administrator",
        ),
        db=db,
    )

    assert registered["role"] == "administrator"
    user = db.find_one(User, {"email": "test@example.com"})
    assert user.role == "administrator"

    login = login_user(
        UserLogin(email="test@example.com", password="secure-password"),
        db=db,
    )

    assert login["role"] == "administrator"
    assert decode_access_token(login["access_token"])["role"] == "administrator"
    assert get_me(principal=principal_for("administrator"), db=db).role == "administrator"


def test_self_service_registration_defaults_to_employee(monkeypatch):
    monkeypatch.delenv("ALLOW_ROLE_ESCALATION_ON_REGISTER", raising=False)
    db = MemorySession()

    registered = register_user(
        UserCreate(
            name="Requested Administrator",
            email="requested-admin@example.com",
            password="secure-password",
            role="administrator",
        ),
        db=db,
    )

    assert registered["role"] == "employee"
    assert db.find_one(User, {"email": "requested-admin@example.com"}).role == "employee"


@pytest.mark.parametrize("role", ["reviewer", "manager", "administrator"])
def test_only_employees_can_create_decisions(role):
    with pytest.raises(HTTPException) as error:
        create_decision(
            DecisionCreate(title="Decision", problem="Problem", reasoning="Reason"),
            principal=principal_for(role),
            db=None,
        )

    assert error.value.status_code == 403


@pytest.mark.parametrize("role", ["employee", "manager", "administrator"])
def test_only_reviewers_can_submit_review_verdicts(role):
    with pytest.raises(HTTPException) as error:
        submit_review_verdict(
            1,
            ReviewVerdict(verdict="Approve Review"),
            principal=principal_for(role),
            db=None,
        )

    assert error.value.status_code == 403


@pytest.mark.parametrize("role", ["employee", "reviewer", "administrator"])
def test_only_managers_can_make_final_decisions(role):
    with pytest.raises(HTTPException) as error:
        approve_decision_by_decision(
            1,
            principal=principal_for(role),
            db=None,
        )

    assert error.value.status_code == 403


@pytest.mark.parametrize("role", ["employee", "reviewer", "manager"])
def test_user_directory_and_audit_logs_are_administrator_only(role):
    principal = principal_for(role)

    with pytest.raises(HTTPException) as users_error:
        get_users(principal=principal, db=None)
    assert users_error.value.status_code == 403

    with pytest.raises(HTTPException) as logs_error:
        get_audit_logs(principal=principal, db=None)
    assert logs_error.value.status_code == 403


@pytest.mark.parametrize("role", ["employee", "reviewer", "administrator"])
def test_reviewer_directory_is_manager_only(role):
    with pytest.raises(HTTPException) as error:
        get_reviewers(principal=principal_for(role), db=None)

    assert error.value.status_code == 403


def test_administrator_manages_persistent_repository_taxonomy():
    db = MemorySession()
    payload = RepositoryTaxonomyUpdate(
        categories=["Hiring", " Product ", "hiring"],
        tags=["Urgent", "urgent", "Compliance"],
    )

    updated = update_repository_taxonomy(
        payload,
        principal=principal_for("administrator"),
        db=db,
    )

    assert updated == {
        "categories": ["Hiring", "Product"],
        "tags": ["Urgent", "Compliance"],
    }
    assert get_repository_taxonomy(principal_for("employee"), db=db) == updated


def test_non_administrators_cannot_change_repository_taxonomy():
    with pytest.raises(HTTPException) as error:
        update_repository_taxonomy(
            RepositoryTaxonomyUpdate(categories=["Hiring"], tags=[]),
            principal=principal_for("manager"),
            db=None,
        )

    assert error.value.status_code == 403


def test_administrator_manages_site_registration_and_maintenance_settings():
    db = MemorySession()
    payload = SystemSettingsUpdate(
        site_name="Decision Hub",
        registration_enabled=False,
        maintenance_mode=True,
    )

    settings = update_system_settings(
        payload,
        principal=principal_for("administrator"),
        db=db,
    )

    assert settings == {
        "site_name": "Decision Hub",
        "registration_enabled": False,
        "maintenance_mode": True,
    }
    assert get_public_system_settings(db=db) == settings


def test_non_administrators_cannot_change_system_settings():
    with pytest.raises(HTTPException) as error:
        update_system_settings(
            SystemSettingsUpdate(site_name="Changed", registration_enabled=True),
            principal=principal_for("manager"),
            db=None,
        )

    assert error.value.status_code == 403


def test_disabled_registration_is_rejected():
    db = MemorySession()
    db.add(KnowledgeRepositoryConfig(registration_enabled=False))

    with pytest.raises(HTTPException) as error:
        register_user(
            UserCreate(
                name="New User",
                email="new@example.com",
                password="secure-password",
                role="employee",
            ),
            db=db,
        )

    assert error.value.status_code == 403


def test_maintenance_mode_blocks_non_admin_login_but_allows_admin_login():
    db = MemorySession()
    db.add(KnowledgeRepositoryConfig(maintenance_mode=True))
    db.add(
        User(
            name="Employee",
            email="employee@example.com",
            password=hash_password("secure-password"),
            role="employee",
        )
    )
    db.add(
        User(
            name="Administrator",
            email="admin@example.com",
            password=hash_password("secure-password"),
            role="administrator",
        )
    )

    with pytest.raises(HTTPException) as error:
        login_user(
            UserLogin(email="employee@example.com", password="secure-password"),
            db=db,
        )
    assert error.value.status_code == 503

    admin_login = login_user(
        UserLogin(email="admin@example.com", password="secure-password"),
        db=db,
    )
    assert admin_login["role"] == "administrator"


def test_maintenance_mode_blocks_existing_non_admin_sessions():
    db = MemorySession()
    db.add(KnowledgeRepositoryConfig(maintenance_mode=True))
    user = User(
        name="Employee",
        email="employee@example.com",
        password=hash_password("secure-password"),
        role="employee",
    )
    db.add(user)
    token, _ = create_access_token(
        user_id=user.id,
        email=user.email,
        role=user.role,
    )

    with patch("main.SessionLocal", return_value=db):
        with pytest.raises(HTTPException) as error:
            get_principal(f"Bearer {token}")

    assert error.value.status_code == 503
