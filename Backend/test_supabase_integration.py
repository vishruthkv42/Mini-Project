import os
import urllib.request
import uuid

import pytest

from storage import SupabaseStorageService


CLOUD_CONFIGURED = bool(
    (os.getenv("SUPABASE_URL") or "").strip()
    and (os.getenv("SUPABASE_SERVICE_ROLE_KEY") or "").strip()
)


@pytest.mark.skipif(not CLOUD_CONFIGURED, reason="Supabase credentials are not configured")
def test_supabase_private_upload_signed_retrieval_and_delete():
    service = SupabaseStorageService.from_environment()
    object_path = f"decisions/integration-tests/{uuid.uuid4().hex}_smoke.txt"
    content = b"Supabase Storage integration check"

    service.upload(object_path, content, "text/plain")
    try:
        objects = service.list_decision_objects("integration-tests")
        assert any(item.get("name") == object_path.rsplit("/", 1)[-1] for item in objects)

        signed_url = service.create_signed_url(object_path)
        with urllib.request.urlopen(signed_url, timeout=20) as response:
            assert response.read() == content
    finally:
        service.delete(object_path)
