"""MongoDB document models used by the API."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import ClassVar


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class MongoDocument:
    id: int | None = None
    collection: ClassVar[str]


@dataclass
class User(MongoDocument):
    collection: ClassVar[str] = "users"
    name: str = ""
    email: str = ""
    password: str = ""
    role: str = "employee"
    created_at: datetime = field(default_factory=utcnow)


@dataclass
class KnowledgeRepositoryConfig(MongoDocument):
    collection: ClassVar[str] = "knowledge_repository_config"
    categories: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    site_name: str = "Expert Decision Replay Platform"
    registration_enabled: bool = True
    maintenance_mode: bool = False


@dataclass
class Decision(MongoDocument):
    collection: ClassVar[str] = "decisions"
    title: str = ""
    problem: str = ""
    reasoning: str = ""
    final_decision: str | None = None
    status: str = "Draft"
    category: str | None = None
    user_id: int | None = None
    reviewer_id: int | None = None
    archived: bool = False
    created_at: datetime = field(default_factory=utcnow)
    updated_at: datetime = field(default_factory=utcnow)


@dataclass
class Alternative(MongoDocument):
    collection: ClassVar[str] = "alternatives"
    name: str = ""
    description: str | None = None
    decision_id: int = 0


@dataclass
class Review(MongoDocument):
    collection: ClassVar[str] = "reviews"
    comment: str = ""
    status: str = "Pending"
    decision_id: int = 0
    reviewer_id: int | None = None
    created_at: datetime = field(default_factory=utcnow)


@dataclass
class DecisionHistory(MongoDocument):
    collection: ClassVar[str] = "decision_history"
    action: str = ""
    description: str | None = None
    decision_id: int = 0
    changed_at: datetime = field(default_factory=utcnow)


@dataclass
class Outcome(MongoDocument):
    collection: ClassVar[str] = "outcomes"
    expected_outcome: str | None = None
    actual_outcome: str | None = None
    result: str | None = None
    decision_id: int = 0


@dataclass
class Document(MongoDocument):
    collection: ClassVar[str] = "documents"
    document_id: int | None = None
    filename: str = ""
    original_filename: str = ""
    filepath: str = ""
    storage_provider: str = "local"
    bucket_name: str | None = None
    object_path: str = ""
    file_size: int | None = None
    content_type: str | None = None
    decision_id: int = 0
    uploaded_by: int | None = None
    uploaded_at: datetime = field(default_factory=utcnow)


@dataclass
class Comment(MongoDocument):
    collection: ClassVar[str] = "comments"
    content: str = ""
    is_meeting_note: bool = False
    decision_id: int = 0
    user_id: int | None = None
    created_at: datetime = field(default_factory=utcnow)


@dataclass
class Approval(MongoDocument):
    collection: ClassVar[str] = "approvals"
    decision_id: int = 0
    requested_by: int = 0
    reviewed_by: int | None = None
    status: str = "Pending"
    comments: str | None = None
    created_at: datetime = field(default_factory=utcnow)
    reviewed_at: datetime | None = None


@dataclass
class Notification(MongoDocument):
    collection: ClassVar[str] = "notifications"
    user_id: int = 0
    decision_id: int | None = None
    title: str = ""
    message: str = ""
    notification_type: str = "info"
    is_read: bool = False
    created_at: datetime = field(default_factory=utcnow)


@dataclass
class AuditLog(MongoDocument):
    collection: ClassVar[str] = "audit_logs"
    user_id: int | None = None
    user_name: str | None = None
    user_role: str | None = None
    action: str = ""
    decision_id: int | None = None
    description: str | None = None
    timestamp: datetime = field(default_factory=utcnow)
