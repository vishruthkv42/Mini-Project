import io
from types import SimpleNamespace
from unittest.mock import patch

import pytest
from fastapi import HTTPException, UploadFile
from starlette.datastructures import Headers

import main
from models import Decision, Document, User
from storage import (
    StorageUnavailableError,
    SupabaseStorageService,
    validate_document_content,
)

PDF = b"%PDF-1.4\nexample document\n"


class FakeBucketClient:
    def __init__(self):
        self.uploads = []
        self.removals = []
        self.signed_urls = []
        self.fail_upload = False
        self.fail_remove = False

    def upload(self, path, content, file_options):
        if self.fail_upload:
            raise RuntimeError("provider unavailable")
        self.uploads.append((path, content, file_options))
        return {"path": path}

    def create_signed_url(self, path, expires_in, options=None):
        self.signed_urls.append((path, expires_in, options))
        return {"signedURL": f"https://storage.example/{path}?ttl={expires_in}"}

    def remove(self, paths):
        if self.fail_remove:
            raise RuntimeError("provider unavailable")
        self.removals.extend(paths)
        return paths

    def list(self, path, options):
        return [{"name": "one.pdf", "metadata": {"size": len(PDF)}}]


class FakeStorageApi:
    def __init__(self):
        self.buckets = []
        self.bucket_client = FakeBucketClient()
        self.created = []
        self.updated = []
        self.fail_list = False

    def list_buckets(self):
        if self.fail_list:
            raise RuntimeError("provider unavailable")
        return SimpleNamespace(data=self.buckets)

    def create_bucket(self, bucket, options):
        self.created.append((bucket, options))
        self.buckets.append({"id": bucket, "name": bucket, **options})

    def update_bucket(self, bucket, options):
        self.updated.append((bucket, options))
        self.buckets = [
            {**item, **options} if item.get("id") == bucket else item
            for item in self.buckets
        ]

    def from_(self, bucket):
        assert bucket == "expert-decision-documents"
        return self.bucket_client


class FakeClient:
    def __init__(self):
        self.storage = FakeStorageApi()


class StorageStub:
    bucket_name = "expert-decision-documents"

    def __init__(self, fail_upload=False, fail_delete=False):
        self.uploads = []
        self.deletions = []
        self.signed_requests = []
        self.fail_upload = fail_upload
        self.fail_delete = fail_delete

    def upload(self, object_path, content, content_type):
        if self.fail_upload:
            raise StorageUnavailableError("Cloud document upload failed.")
        self.uploads.append((object_path, content, content_type))

    def create_signed_url(self, object_path, expires_in=300, download_filename=None):
        self.signed_requests.append((object_path, expires_in, download_filename))
        return f"https://storage.example/{object_path}?ttl={expires_in}"

    def delete(self, object_path):
        if self.fail_delete:
            raise StorageUnavailableError("Cloud document deletion failed.")
        self.deletions.append(object_path)


class MemorySession:
    def __init__(self, decision=None, fail_commit=False):
        self.decision = decision
        self.records = []
        self.deleted = []
        self.next_id = 1
        self.fail_commit = fail_commit

    def find_one(self, model, filters):
        if model is Decision and self.decision and filters.get("id") == self.decision.id:
            return self.decision
        return next(
            (
                record
                for record in self.records
                if isinstance(record, model)
                and all(getattr(record, key) == value for key, value in filters.items())
            ),
            None,
        )

    def add(self, record):
        if record.id is None:
            record.id = self.next_id
            self.next_id += 1
        self.records.append(record)

    def delete(self, record):
        self.deleted.append(record)

    def commit(self):
        if self.fail_commit:
            self.fail_commit = False
            raise RuntimeError("MongoDB unavailable")
        for record in self.deleted:
            if record in self.records:
                self.records.remove(record)
        self.deleted.clear()


class TestPrincipal:
    @staticmethod
    def user(role="employee", user_id=1):
        return main.Principal(
            User(id=user_id, name="Test User", email="test@example.test", role=role)
        )


def make_upload(filename="brief.pdf", content=PDF, content_type="text/plain"):
    return UploadFile(
        file=io.BytesIO(content),
        filename=filename,
        headers=Headers({"content-type": content_type}),
    )


def make_service(monkeypatch, service):
    monkeypatch.setattr(main, "get_storage_service", lambda: service)


def test_supabase_service_creates_private_bucket_and_uploads_without_upsert():
    client = FakeClient()
    service = SupabaseStorageService(client)

    service.upload("decisions/4/unique_brief.pdf", PDF, "application/pdf")

    bucket_name, options = client.storage.created[0]
    assert bucket_name == "expert-decision-documents"
    assert options["public"] is False
    assert client.storage.bucket_client.uploads[0][0] == "decisions/4/unique_brief.pdf"
    assert client.storage.bucket_client.uploads[0][2]["upsert"] == "false"
    assert client.storage.bucket_client.uploads[0][2]["content-type"] == "application/pdf"


def test_supabase_service_fixes_public_bucket():
    client = FakeClient()
    client.storage.buckets = [{"id": "expert-decision-documents", "public": True}]

    SupabaseStorageService(client).ensure_private_bucket()

    assert client.storage.updated[0][1]["public"] is False


def test_supabase_service_reports_upload_failure():
    client = FakeClient()
    client.storage.bucket_client.fail_upload = True

    with pytest.raises(StorageUnavailableError):
        SupabaseStorageService(client).upload("decisions/4/file.pdf", PDF, "application/pdf")


def test_supabase_service_creates_short_lived_signed_url():
    service = SupabaseStorageService(FakeClient())

    signed_url = service.create_signed_url("decisions/4/file.pdf", 300)

    assert signed_url == "https://storage.example/decisions/4/file.pdf?ttl=300"


def test_supabase_service_sets_original_filename_for_signed_download():
    client = FakeClient()
    service = SupabaseStorageService(client)

    service.create_signed_url("decisions/4/file.pdf", 300, "original name.pdf")

    assert client.storage.bucket_client.signed_urls[0][2] == {
        "download": "original name.pdf"
    }


def test_supabase_service_lists_and_deletes_decision_objects():
    client = FakeClient()
    service = SupabaseStorageService(client)

    objects = service.list_decision_objects(4)
    service.delete("decisions/4/file.pdf")

    assert objects[0]["name"] == "one.pdf"
    assert client.storage.bucket_client.removals == ["decisions/4/file.pdf"]


def test_supabase_service_reports_provider_unavailable():
    client = FakeClient()
    client.storage.fail_list = True

    with pytest.raises(StorageUnavailableError):
        SupabaseStorageService(client).check_health()


def test_content_validation_rejects_mime_mismatch_and_uses_detected_type():
    assert validate_document_content("brief.pdf", PDF, 1024) == "application/pdf"
    with pytest.raises(ValueError, match="do not match a PDF"):
        validate_document_content("brief.pdf", b"not a pdf", 1024)


def test_content_validation_rejects_unsupported_type_and_excess_size():
    with pytest.raises(ValueError, match="Unsupported file type"):
        validate_document_content("script.exe", b"MZ", 1024)
    with pytest.raises(OverflowError, match="size limit"):
        validate_document_content("brief.txt", b"a" * 11, 10)


def test_upload_persists_supabase_metadata_and_ignores_client_mime(monkeypatch):
    storage = StorageStub()
    make_service(monkeypatch, storage)
    decision = Decision(id=4, title="Decision", user_id=1)
    db = MemorySession(decision)

    doc = main.upload_document(
        4,
        principal=TestPrincipal.user(),
        db=db,
        file=make_upload(),
    )

    assert doc.storage_provider == "supabase"
    assert doc.document_id == doc.id
    assert doc.bucket_name == storage.bucket_name
    assert doc.object_path.startswith("decisions/4/")
    assert doc.filepath == ""
    assert doc.content_type == "application/pdf"
    assert doc.file_size == len(PDF)
    assert storage.uploads[0][1] == PDF


def test_upload_uses_unique_object_paths_for_duplicate_filenames(monkeypatch):
    storage = StorageStub()
    make_service(monkeypatch, storage)
    db = MemorySession(Decision(id=4, title="Decision", user_id=1))

    first = main.upload_document(4, principal=TestPrincipal.user(), db=db, file=make_upload())
    second = main.upload_document(4, principal=TestPrincipal.user(), db=db, file=make_upload())

    assert first.object_path != second.object_path


def test_cloud_upload_failure_does_not_persist_metadata(monkeypatch):
    storage = StorageStub(fail_upload=True)
    make_service(monkeypatch, storage)
    db = MemorySession(Decision(id=4, title="Decision", user_id=1))

    with pytest.raises(HTTPException) as error:
        main.upload_document(4, principal=TestPrincipal.user(), db=db, file=make_upload())

    assert error.value.status_code == 503
    assert not any(isinstance(record, Document) for record in db.records)


def test_unauthorized_role_cannot_upload(monkeypatch):
    storage = StorageStub()
    make_service(monkeypatch, storage)
    db = MemorySession(Decision(id=4, title="Decision", user_id=1))

    with pytest.raises(HTTPException) as error:
        main.upload_document(
            4,
            principal=TestPrincipal.user(role="manager"),
            db=db,
            file=make_upload(),
        )

    assert error.value.status_code == 403
    assert storage.uploads == []


def test_unauthorized_user_cannot_get_document_access(monkeypatch):
    storage = StorageStub()
    make_service(monkeypatch, storage)
    doc = Document(
        id=9,
        document_id=9,
        filename="brief.pdf",
        original_filename="brief.pdf",
        storage_provider="supabase",
        object_path="decisions/4/brief.pdf",
        decision_id=4,
        uploaded_by=1,
    )
    db = MemorySession(Decision(id=4, title="Decision", user_id=1))
    db.records.append(doc)

    with pytest.raises(HTTPException) as error:
        main.get_document_access(9, principal=TestPrincipal.user(user_id=2), db=db)

    assert error.value.status_code == 403
    assert not storage.uploads


def test_authorized_user_gets_fresh_signed_url(monkeypatch):
    storage = StorageStub()
    make_service(monkeypatch, storage)
    doc = Document(
        id=9,
        document_id=9,
        filename="brief.pdf",
        original_filename="brief.pdf",
        storage_provider="supabase",
        object_path="decisions/4/brief.pdf",
        decision_id=4,
        uploaded_by=1,
    )
    db = MemorySession(Decision(id=4, title="Decision", user_id=1))
    db.records.append(doc)

    result = main.get_document_access(9, principal=TestPrincipal.user(), db=db)

    assert result["storage_provider"] == "supabase"
    assert result["signed_url"].startswith("https://storage.example/")
    assert result["expires_in"] == 300


def test_authorized_download_signed_url_uses_original_filename(monkeypatch):
    storage = StorageStub()
    make_service(monkeypatch, storage)
    doc = Document(
        id=9,
        document_id=9,
        filename="brief.pdf",
        original_filename="decision evidence.pdf",
        storage_provider="supabase",
        object_path="decisions/4/brief.pdf",
        decision_id=4,
        uploaded_by=1,
    )
    db = MemorySession(Decision(id=4, title="Decision", user_id=1))
    db.records.append(doc)

    main.get_document_access(
        9, download=True, principal=TestPrincipal.user(), db=db
    )

    assert storage.signed_requests[0][2] == "decision evidence.pdf"


def test_delete_removes_cloud_object_and_mongodb_metadata(monkeypatch):
    storage = StorageStub()
    make_service(monkeypatch, storage)
    doc = Document(
        id=9,
        document_id=9,
        filename="brief.pdf",
        original_filename="brief.pdf",
        storage_provider="supabase",
        object_path="decisions/4/brief.pdf",
        decision_id=4,
        uploaded_by=1,
    )
    db = MemorySession(Decision(id=4, title="Decision", user_id=1))
    db.records.append(doc)

    result = main.delete_document(9, principal=TestPrincipal.user(), db=db)

    assert result["message"] == "Document deleted"
    assert storage.deletions == ["decisions/4/brief.pdf"]
    assert db.find_one(Document, {"id": 9}) is None


def test_metadata_failure_attempts_cloud_cleanup(monkeypatch):
    storage = StorageStub()
    make_service(monkeypatch, storage)
    db = MemorySession(Decision(id=4, title="Decision", user_id=1), fail_commit=True)

    with pytest.raises(HTTPException) as error:
        main.upload_document(4, principal=TestPrincipal.user(), db=db, file=make_upload())

    assert error.value.status_code == 503
    assert len(storage.uploads) == 1
    assert storage.deletions == [storage.uploads[0][0]]
    assert not any(isinstance(record, Document) for record in db.records)
