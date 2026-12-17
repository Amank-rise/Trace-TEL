"""Tests for at-rest encryption, JWT revocation, IP rate limiting, and security headers."""
from __future__ import annotations

import hashlib
import io
import asyncio
import time
import uuid
from contextlib import asynccontextmanager
from typing import AsyncGenerator
from unittest.mock import MagicMock, patch

import polars as pl
import pytest
import pytest_asyncio
import jwt as pyjwt
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.core.crypto import ENVELOPE_MAGIC, decrypt_at_rest, encrypt_at_rest
from app.core.mfa import _totp_at
from app.core.privacy import mask_analytics_data, mask_imei, mask_ip, mask_msisdn, should_mask_pii
from app.core.security import (
    clear_rate_limits,
    clear_revoked_tokens,
    hash_password,
)
from fastapi import HTTPException
from app.db.base import Base
from app.db.models import Case, CaseMember, CorrelationFinding, EvidenceFile, Report, User
from app.ingestion.parquet_writer import read_parquet_file, write_parquet
from app.ingestion.vault_writer import read_vault_bytes, write_to_vault
from app.reports.service import write_report_atomic

_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
_session_factory = async_sessionmaker(
    _engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


@pytest_asyncio.fixture(scope="module", autouse=True)
async def setup_hardening_db():
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    yield
    async with _engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await _engine.dispose()


async def _test_db() -> AsyncGenerator[AsyncSession, None]:
    async with _session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@pytest_asyncio.fixture
async def sec_client():
    from app.db.session import get_db
    from app.main import app

    clear_rate_limits()
    clear_revoked_tokens()
    prev = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = _test_db
    original_execute = AsyncSession.execute

    async def execute_no_pg_lock(self, statement, parameters=None, **kwargs):
        if "pg_advisory_xact_lock" in str(statement):
            return MagicMock()
        return await original_execute(self, statement, parameters, **kwargs)

    try:
        with patch.object(AsyncSession, "execute", new=execute_no_pg_lock):
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="https://testserver",
                headers={"Origin": "http://localhost:3000"},
            ) as client:
                yield client
    finally:
        clear_rate_limits()
        clear_revoked_tokens()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)


@pytest.mark.asyncio
async def test_state_changing_request_rejects_untrusted_origin(sec_client: AsyncClient):
    response = await sec_client.post(
        "/api/v1/auth/logout",
        headers={"Origin": "http://untrusted.invalid"},
    )
    assert response.status_code == 403


@pytest.mark.asyncio
async def test_login_rotates_existing_session_tokens(sec_client: AsyncClient):
    username = f"rotate_user_{uuid.uuid4().hex[:8]}"
    password = "StrongPass!2026"
    async with _session_factory() as db:
        db.add(
            User(
                username=username,
                password_hash=hash_password(password),
                role="INVESTIGATOR",
                is_active=True,
                failed_attempts=0,
            )
        )
        await db.commit()

    first_login = await sec_client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert first_login.status_code == 200
    old_access_token = first_login.cookies.get("access_token")
    assert old_access_token
    assert "httponly" in first_login.headers["set-cookie"].lower()
    assert "samesite=strict" in first_login.headers["set-cookie"].lower()

    second_login = await sec_client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert second_login.status_code == 200

    from app.core.security import decode_token

    with pytest.raises(HTTPException, match="revoked"):
        decode_token(old_access_token)


def test_jwt_decoder_rejects_non_configured_algorithm():
    from app.core.security import create_access_token, decode_token

    valid_token = create_access_token({"sub": "algorithm-test"})
    assert decode_token(valid_token)["sub"] == "algorithm-test"

    alternate_token = pyjwt.encode(
        {"sub": "algorithm-test"},
        settings.JWT_SECRET,
        algorithm="HS512",
    )
    with pytest.raises(HTTPException) as error:
        decode_token(alternate_token)
    assert error.value.status_code == 401


@pytest.mark.asyncio
async def test_heavy_job_slot_limits_concurrency_and_releases_after_timeout(monkeypatch):
    from app.core import heavy_jobs

    first_slot_generator = heavy_jobs.require_heavy_job_slot()
    first_slot = await first_slot_generator.__anext__()
    try:
        with pytest.raises(HTTPException) as busy:
            await heavy_jobs.require_heavy_job_slot().__anext__()
        assert busy.value.status_code == 429

        monkeypatch.setattr(heavy_jobs, "HEAVY_JOB_TIMEOUT_SECONDS", 0.01)
        with pytest.raises(HTTPException) as timeout:
            await first_slot.run_sync(time.sleep, 0.05)
        assert timeout.value.status_code == 504

        await asyncio.sleep(0.06)
    finally:
        await first_slot_generator.aclose()

    next_slot_generator = heavy_jobs.require_heavy_job_slot()
    next_slot = await next_slot_generator.__anext__()
    await next_slot_generator.aclose()


@pytest.mark.asyncio
async def test_at_rest_encryption_covers_vault_parquet_and_reports(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "ENCRYPT_AT_REST", True)
    monkeypatch.setattr(
        settings,
        "STORAGE_ENCRYPTION_KEY",
        "c" * 64,
    )
    monkeypatch.setattr(settings, "VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "DUCKDB_PATH", str(tmp_path / "analytical"))
    monkeypatch.setattr(settings, "REPORT_PATH", str(tmp_path / "reports"))

    case_id = uuid.uuid4()
    file_id = uuid.uuid4()
    user_id = uuid.uuid4()
    raw_csv = b"a_party,b_party\n+919876543210,+919811112222\n"
    raw_sha = hashlib.sha256(raw_csv).hexdigest()

    async with _session_factory() as db:
        # Vault write encrypts on disk while keeping plaintext SHA-256 in DB
        ev = await write_to_vault(
            content_bytes=raw_csv,
            sha256_hash=raw_sha,
            original_filename="evidence.csv",
            case_id=str(case_id),
            dataset_type="CDR",
            uploaded_by=str(user_id),
            db=db,
            file_id=file_id,
        )
        assert ev.sha256_hash == raw_sha
        await db.rollback()

    from pathlib import Path

    on_disk_vault = Path(ev.vault_storage_path).read_bytes()
    assert on_disk_vault.startswith(ENVELOPE_MAGIC)
    assert b"+919876543210" not in on_disk_vault
    assert read_vault_bytes(ev.vault_storage_path, case_id) == raw_csv

    # Wrong AAD (case ID) or tampered ciphertext fails verification
    with pytest.raises(ValueError):
        decrypt_at_rest(on_disk_vault, aad=str(uuid.uuid4()).encode("utf-8"))
    tampered = bytearray(on_disk_vault)
    tampered[-1] ^= 0xFF
    with pytest.raises(ValueError):
        decrypt_at_rest(bytes(tampered), aad=str(case_id).encode("utf-8"))

    # Legacy plaintext blobs remain readable without ENVELOPE_MAGIC
    assert decrypt_at_rest(b"legacy-plain-csv", aad=b"x") == b"legacy-plain-csv"

    # Parquet encrypts at rest and decrypts via helper
    df = pl.DataFrame([{"a_party_norm": "+919876543210", "source_row_num": 1}])
    pq_path = write_parquet(df, str(case_id), "CDR", str(file_id))
    assert Path(pq_path).read_bytes().startswith(ENVELOPE_MAGIC)
    loaded_df = read_parquet_file(pq_path, case_id)
    assert loaded_df["a_party_norm"].to_list() == ["+919876543210"]

    # Report write encrypts on disk and returns plaintext SHA-256
    report_bytes = b"confidential-dossier-payload"
    rpt_path, rpt_digest = write_report_atomic(
        uuid.uuid4(), case_id, "PDF", report_bytes
    )
    on_disk_rpt = Path(rpt_path).read_bytes()
    assert on_disk_rpt.startswith(ENVELOPE_MAGIC)
    assert b"confidential-dossier" not in on_disk_rpt
    assert rpt_digest == hashlib.sha256(report_bytes).hexdigest()
    assert decrypt_at_rest(on_disk_rpt, aad=str(case_id).encode("utf-8")) == report_bytes


def test_chunked_at_rest_encryption_authenticates_each_stream(monkeypatch):
    from app.core.crypto import (
        STREAM_ENVELOPE_MAGIC,
        decrypt_stream_at_rest,
        encrypt_stream_at_rest,
    )

    monkeypatch.setattr(settings, "ENCRYPT_AT_REST", True)
    monkeypatch.setattr(settings, "STORAGE_ENCRYPTION_KEY", None)
    monkeypatch.setattr(settings, "JWT_SECRET", "stream-test-secret-with-sufficient-entropy")
    aad = b"case-bound-data"
    plaintext = b"telecom-evidence-row\n" * 10_000
    encrypted = io.BytesIO()
    encrypt_stream_at_rest(io.BytesIO(plaintext), encrypted, aad=aad, chunk_bytes=1024)
    encrypted_bytes = encrypted.getvalue()

    assert encrypted_bytes.startswith(STREAM_ENVELOPE_MAGIC)
    assert plaintext not in encrypted_bytes

    restored = io.BytesIO()
    decrypt_stream_at_rest(io.BytesIO(encrypted_bytes), restored, aad=aad)
    assert restored.getvalue() == plaintext

    with pytest.raises(ValueError, match="authentication"):
        decrypt_stream_at_rest(io.BytesIO(encrypted_bytes), io.BytesIO(), aad=b"wrong-case")
    tampered = bytearray(encrypted_bytes)
    tampered[-1] ^= 0x01
    with pytest.raises(ValueError, match="authentication"):
        decrypt_stream_at_rest(io.BytesIO(tampered), io.BytesIO(), aad=aad)


@pytest.mark.asyncio
async def test_logout_and_refresh_revoke_tokens_and_rate_limit_blocks_flooding(
    sec_client: AsyncClient, monkeypatch
):
    username = f"sec_user_{uuid.uuid4().hex[:8]}"
    async with _session_factory() as db:
        db.add(
            User(
                username=username,
                password_hash=hash_password("StrongPass!2026"),
                role="INVESTIGATOR",
                is_active=True,
                failed_attempts=0,
            )
        )
        await db.commit()

    login_resp = await sec_client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "StrongPass!2026"},
    )
    assert login_resp.status_code == 200
    old_access = login_resp.cookies.get("access_token")
    old_refresh = login_resp.cookies.get("refresh_token")
    assert old_access and old_refresh

    # Security headers and no-store cache control are attached to API responses
    assert login_resp.headers["x-content-type-options"] == "nosniff"
    assert login_resp.headers["x-frame-options"] == "DENY"
    assert login_resp.headers["referrer-policy"] == "no-referrer"
    assert "no-store" in login_resp.headers["cache-control"]

    # Refresh rotates tokens and revokes the old refresh token
    sec_client.cookies.set("access_token", old_access)
    sec_client.cookies.set("refresh_token", old_refresh)
    refresh_resp = await sec_client.post("/api/v1/auth/refresh")
    assert refresh_resp.status_code == 200
    new_access = refresh_resp.cookies.get("access_token")
    new_refresh = refresh_resp.cookies.get("refresh_token")
    assert new_access and new_refresh and new_refresh != old_refresh

    # Replaying the rotated old refresh token is rejected
    sec_client.cookies.set("refresh_token", old_refresh)
    replay_refresh = await sec_client.post("/api/v1/auth/refresh")
    assert replay_refresh.status_code == 401

    # Logout revokes both current access and current refresh tokens immediately
    sec_client.cookies.set("access_token", new_access)
    sec_client.cookies.set("refresh_token", new_refresh)
    logout_resp = await sec_client.post("/api/v1/auth/logout")
    assert logout_resp.status_code == 204

    sec_client.cookies.set("access_token", new_access)
    post_logout_me = await sec_client.get("/api/v1/users/me")
    assert post_logout_me.status_code == 401

    sec_client.cookies.set("refresh_token", new_refresh)
    post_logout_refresh = await sec_client.post("/api/v1/auth/refresh")
    assert post_logout_refresh.status_code == 401

    # IP-based login rate limiting returns 429 after exceeding max attempts
    monkeypatch.setattr(settings, "LOGIN_RATE_LIMIT_PER_MINUTE", 2)
    clear_rate_limits()
    for _ in range(2):
        r = await sec_client.post(
            "/api/v1/auth/login",
            json={"username": username, "password": "WrongPassword!99"},
        )
        assert r.status_code == 401
    blocked = await sec_client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "WrongPassword!99"},
    )
    assert blocked.status_code == 429


def test_x_forwarded_for_ignored_from_untrusted_peer(monkeypatch):
    from starlette.requests import Request
    from app.api.v1.auth import _get_client_ip

    monkeypatch.setattr(settings, "TRUSTED_PROXY_IPS", ["127.0.0.1"])
    scope_untrusted = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/auth/login",
        "headers": [(b"x-forwarded-for", b"10.0.0.99")],
        "client": ("198.51.100.77", 12345),
    }
    assert _get_client_ip(Request(scope_untrusted)) == "198.51.100.77"

    scope_trusted = {
        "type": "http",
        "method": "POST",
        "path": "/api/v1/auth/login",
        "headers": [(b"x-forwarded-for", b"10.0.0.99")],
        "client": ("127.0.0.1", 12345),
    }
    assert _get_client_ip(Request(scope_trusted)) == "10.0.0.99"


@pytest.mark.asyncio
async def test_pii_masking_export_gate_and_strict_admin_isolation(
    sec_client: AsyncClient, tmp_path, monkeypatch
):
    from app.reports.service import write_report_atomic

    monkeypatch.setattr(settings, "REPORT_PATH", str(tmp_path / "reports"))
    monkeypatch.setattr(settings, "MASK_PII_FOR_VIEWERS", True)

    viewer_name = f"viewer_{uuid.uuid4().hex[:8]}"
    analyst_name = f"analyst_{uuid.uuid4().hex[:8]}"
    admin_name = f"admin_{uuid.uuid4().hex[:8]}"
    async with _session_factory() as db:
        viewer = User(
            username=viewer_name,
            password_hash=hash_password("ViewerPass!2026"),
            role="INVESTIGATOR",
            is_active=True,
            failed_attempts=0,
        )
        analyst = User(
            username=analyst_name,
            password_hash=hash_password("AnalystPass!2026"),
            role="INVESTIGATOR",
            is_active=True,
            failed_attempts=0,
        )
        admin = User(
            username=admin_name,
            password_hash=hash_password("AdminPass!2026"),
            role="ADMIN",
            is_active=True,
            failed_attempts=0,
        )
        db.add_all([viewer, analyst, admin])
        await db.flush()

        case = Case(
            case_number=f"SEC-{uuid.uuid4().hex[:8]}",
            title="Masking & Isolation Case",
            status="OPEN",
            created_by=analyst.user_id,
        )
        db.add(case)
        await db.flush()
        db.add_all(
            [
                CaseMember(case_id=case.case_id, user_id=viewer.user_id, case_role="VIEWER"),
                CaseMember(case_id=case.case_id, user_id=analyst.user_id, case_role="ANALYST"),
            ]
        )
        db.add(
            CorrelationFinding(
                case_id=case.case_id,
                rule_code="COMMON_CONTACT_BRIDGE",
                rule_description="Shared bridge",
                rule_params_json={},
                primary_entity="+919876543210",
                secondary_entity="+919988776655",
                confidence_note="Lead",
                source_refs_json={},
                analyst_status="UNVERIFIED",
            )
        )
        rpt_id = uuid.uuid4()
        rpt_path, rpt_sha = write_report_atomic(rpt_id, case.case_id, "PDF", b"secret-pdf")
        db.add(
            Report(
                report_id=rpt_id,
                case_id=case.case_id,
                report_type="PDF",
                filter_snapshot_json={},
                report_sha256=rpt_sha,
                storage_path=rpt_path,
                manifest_json={},
                generated_by=analyst.user_id,
                app_version="1.0.0",
            )
        )
        await db.commit()
        case_id = case.case_id

    # Verify PII masking unit helpers
    assert should_mask_pii("AUDITOR", None) is True
    assert should_mask_pii("INVESTIGATOR", "VIEWER") is True
    assert should_mask_pii("INVESTIGATOR", "ANALYST") is False
    assert mask_msisdn("+919876543210") == "+91******3210"
    assert mask_imei("352099112233445") == "35*********3445"
    assert mask_ip("192.168.10.25") == "192.168.*.*"
    masked_graph = mask_analytics_data(
        {"nodes": [{"id": "SUB:+919876543210", "label": "+919876543210", "kind": "SUBSCRIBER"}]},
        mask=True,
    )
    assert masked_graph["nodes"][0]["label"] == "+91******3210"

    # VIEWER gets masked entities on /findings and is blocked from downloading raw report
    await sec_client.post("/api/v1/auth/login", json={"username": viewer_name, "password": "ViewerPass!2026"})
    viewer_findings = await sec_client.get(f"/api/v1/cases/{case_id}/analytics/findings")
    assert viewer_findings.status_code == 200
    assert viewer_findings.json()["items"][0]["primary_entity"] == "+91******3210"
    viewer_dl = await sec_client.get(f"/api/v1/cases/{case_id}/reports/{rpt_id}/download")
    assert viewer_dl.status_code == 403

    # ANALYST gets unmasked entities and can download when REQUIRE_SUPERVISOR_EXPORT is False
    await sec_client.post("/api/v1/auth/login", json={"username": analyst_name, "password": "AnalystPass!2026"})
    analyst_findings = await sec_client.get(f"/api/v1/cases/{case_id}/analytics/findings")
    assert analyst_findings.status_code == 200
    assert analyst_findings.json()["items"][0]["primary_entity"] == "+919876543210"
    analyst_dl = await sec_client.get(f"/api/v1/cases/{case_id}/reports/{rpt_id}/download")
    assert analyst_dl.status_code == 200
    assert "Confidential - Downloaded by" in analyst_dl.headers["x-tracetel-watermark"]

    # When REQUIRE_SUPERVISOR_EXPORT=True, ANALYST is blocked from export
    monkeypatch.setattr(settings, "REQUIRE_SUPERVISOR_EXPORT", True)
    blocked_dl = await sec_client.get(f"/api/v1/cases/{case_id}/reports/{rpt_id}/download")
    assert blocked_dl.status_code == 403

    # When STRICT_ADMIN_CASE_ISOLATION=True, non-member ADMIN cannot view the case
    monkeypatch.setattr(settings, "STRICT_ADMIN_CASE_ISOLATION", True)
    await sec_client.post("/api/v1/auth/login", json={"username": admin_name, "password": "AdminPass!2026"})
    admin_denied = await sec_client.get(f"/api/v1/cases/{case_id}/analytics/findings")
    assert admin_denied.status_code == 403


@pytest.mark.asyncio
async def test_xlsx_evidence_upload_ingests_preamble_end_to_end(
    sec_client: AsyncClient, tmp_path, monkeypatch
):
    from openpyxl import Workbook
    from pathlib import Path
    from sqlalchemy import select
    from app.core.crypto import STREAM_ENVELOPE_MAGIC
    from app.db.models import EvidenceFile

    monkeypatch.setattr(settings, "VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "DUCKDB_PATH", str(tmp_path / "analytical"))
    monkeypatch.setattr(settings, "ENCRYPT_AT_REST", True)

    username = f"xlsx_uploader_{uuid.uuid4().hex[:8]}"
    password = "UploadPass!2026"
    user_id = uuid.uuid4()
    case_id = uuid.uuid4()
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(["Operator export"])
    worksheet.append(["Event Time", "Subscriber ID", "Cell ID"])
    worksheet.append(["2026-12-14T10:00:00Z", "+919123456789", "404-11-9988-77665"])
    stream = io.BytesIO()
    workbook.save(stream)

    async with _session_factory() as db:
        db.add(
            User(
                user_id=user_id,
                username=username,
                password_hash=hash_password(password),
                role="INVESTIGATOR",
                is_active=True,
                failed_attempts=0,
            )
        )
        case = Case(
            case_id=case_id,
            case_number=f"XLSX-{uuid.uuid4().hex[:8]}",
            title="XLSX upload integration test",
            status="OPEN",
            created_by=user_id,
        )
        db.add(case)
        await db.flush()
        db.add(CaseMember(case_id=case_id, user_id=user_id, case_role="ANALYST"))
        await db.commit()

    login = await sec_client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert login.status_code == 200

    response = await sec_client.post(
        f"/api/v1/cases/{case_id}/evidence/upload",
        data={"dataset_type": "TOWER"},
        files={
            "file": (
                "tower-dump.xlsx",
                stream.getvalue(),
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            )
        },
    )

    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["quality_summary"]["total_rows"] == 1
    assert payload["sample_rows"][0]["Subscriber ID"] == "+919123456789"

    row_response = await sec_client.get(
        f"/api/v1/cases/{case_id}/evidence/{payload['file_id']}/row/1"
    )
    assert row_response.status_code == 200
    assert row_response.json()["Subscriber ID"] == "+919123456789"

    raw_rows_response = await sec_client.get(
        f"/api/v1/cases/{case_id}/evidence/{payload['file_id']}/raw-rows?limit=1"
    )
    assert raw_rows_response.status_code == 200
    raw_rows_payload = raw_rows_response.json()
    subscriber_index = raw_rows_payload["headers"].index("Subscriber ID")
    assert (
        raw_rows_payload["rows"][0]["raw_values"][subscriber_index]
        == "+919123456789"
    )

    async with _session_factory() as db:
        evidence = await db.scalar(
            select(EvidenceFile).where(EvidenceFile.file_id == payload["file_id"])
        )
        assert evidence is not None
        assert evidence.total_rows == 1
        stored_evidence = Path(evidence.vault_storage_path).read_bytes()
        assert stored_evidence.startswith(STREAM_ENVELOPE_MAGIC)


@pytest.mark.asyncio
async def test_opencellid_import_processes_multiple_bounded_batches(
    sec_client: AsyncClient, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "DUCKDB_PATH", str(tmp_path / "analytical"))
    monkeypatch.setattr(settings, "ENCRYPT_AT_REST", False)

    username = f"cell_import_{uuid.uuid4().hex[:8]}"
    password = "CellImportPass!2026"
    user_id = uuid.uuid4()
    case_id = uuid.uuid4()
    async with _session_factory() as db:
        db.add(
            User(
                user_id=user_id,
                username=username,
                password_hash=hash_password(password),
                role="SUPERVISOR",
                is_active=True,
                failed_attempts=0,
            )
        )
        case = Case(
            case_id=case_id,
            case_number=f"CELL-{uuid.uuid4().hex[:8]}",
            title="OpenCellID streaming integration test",
            status="OPEN",
            created_by=user_id,
        )
        db.add(case)
        await db.flush()
        db.add(CaseMember(case_id=case_id, user_id=user_id, case_role="ANALYST"))
        await db.commit()

    login = await sec_client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert login.status_code == 200

    lines = [
        "radio,mcc,net,area,cell,unit,lat,lon,range,samples,created,updated"
    ]
    lines.extend(
        f"LTE,404,10,21001,{cell_id},12,28.5355,77.391,1500,9,1700000000,1710000000"
        for cell_id in range(1, 502)
    )
    response = await sec_client.post(
        f"/api/v1/cases/{case_id}/cell-sites/import",
        files={
            "file": (
                "opencellid.csv",
                "\n".join(lines).encode("utf-8"),
                "text/csv",
            )
        },
    )

    assert response.status_code == 201, response.text
    payload = response.json()
    assert payload["upserted"] == 501
    assert payload["attribution"].startswith("Cell tower data from OpenCellID")


@pytest.mark.asyncio
async def test_raw_evidence_view_pages_exact_rows_and_logs_access(
    sec_client: AsyncClient, tmp_path, monkeypatch
):
    from sqlalchemy import select
    from openpyxl import Workbook

    from app.db.models import AuditLog, EvidenceFile

    monkeypatch.setattr(settings, "VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "DUCKDB_PATH", str(tmp_path / "analytical"))
    monkeypatch.setattr(settings, "ENCRYPT_AT_REST", False)
    monkeypatch.setattr(settings, "MASK_PII_FOR_VIEWERS", True)

    username = f"raw_viewer_{uuid.uuid4().hex[:8]}"
    user_id = uuid.uuid4()
    case_id = uuid.uuid4()
    cdr_file_id = uuid.uuid4()
    cell_file_id = uuid.uuid4()
    tower_file_id = uuid.uuid4()
    cdr_bytes = (
        "Operator report\nGenerated for review\n"
        "Calling Number,Called Number,Duration\n"
        '+919876543210,"Target\nOne",30\n'
        "+918765432109,Target Two,00:45\n"
        "+919888777666,Target One,60\n"
    ).encode()
    cell_bytes = (
        "Reference export\nCell ID,Latitude,Longitude\n"
        "404-11-1234-56789,28.6139,77.2090\n"
    ).encode()
    workbook = Workbook()
    worksheet = workbook.active
    worksheet.append(["Tower export"])
    worksheet.append(["Event Time", "Subscriber ID", "Cell ID"])
    worksheet.append(["2026-12-14T10:00:00Z", "+919123456789", "404-11-9988-77665"])
    tower_stream = io.BytesIO()
    workbook.save(tower_stream)
    tower_bytes = tower_stream.getvalue()
    async with _session_factory() as db:
        user = User(
            user_id=user_id,
            username=username,
            password_hash=hash_password("RawViewPass!2026"),
            role="INVESTIGATOR",
            is_active=True,
            failed_attempts=0,
        )
        db.add(user)
        case = Case(
            case_id=case_id,
            case_number=f"RAW-{uuid.uuid4().hex[:8]}",
            title="Raw source viewer test",
            status="OPEN",
            created_by=user_id,
        )
        db.add(case)
        await db.flush()
        db.add(CaseMember(case_id=case_id, user_id=user_id, case_role="ANALYST"))
        cdr_file = await write_to_vault(
            content_bytes=cdr_bytes,
            sha256_hash=hashlib.sha256(cdr_bytes).hexdigest(),
            original_filename="operator-cdr.csv",
            case_id=str(case_id),
            dataset_type="CDR",
            uploaded_by=str(user_id),
            db=db,
            file_id=cdr_file_id,
        )
        cdr_file.total_rows = 3
        cell_file = await write_to_vault(
            content_bytes=cell_bytes,
            sha256_hash=hashlib.sha256(cell_bytes).hexdigest(),
            original_filename="cell-sites.csv",
            case_id=str(case_id),
            dataset_type="CELL_SITE",
            uploaded_by=str(user_id),
            db=db,
            file_id=cell_file_id,
        )
        cell_file.total_rows = 1
        tower_file = await write_to_vault(
            content_bytes=tower_bytes,
            sha256_hash=hashlib.sha256(tower_bytes).hexdigest(),
            original_filename="tower-dump.xlsx",
            case_id=str(case_id),
            dataset_type="TOWER",
            uploaded_by=str(user_id),
            db=db,
            file_id=tower_file_id,
        )
        tower_file.total_rows = 1
        write_parquet(
            pl.DataFrame(
                {
                    "source_row_num": [1, 2, 3],
                    "a_party_norm": ["+919876543210", "+918765432109", "+919888777666"],
                    "duration_sec": [30, 45, 60],
                    "raw_row_json": ["{}"] * 3,
                    "file_id": [str(cdr_file_id)] * 3,
                }
            ),
            str(case_id),
            "CDR",
            str(cdr_file_id),
        )
        write_parquet(
            pl.DataFrame(
                {
                    "source_row_num": [1],
                    "subscriber_id_norm": ["+919123456789"],
                    "cell_id_norm": ["404-11-9988-77665"],
                    "event_time_utc": ["2026-12-14T10:00:00+00:00"],
                    "raw_row_json": ["{}"],
                    "file_id": [str(tower_file_id)],
                }
            ),
            str(case_id),
            "TOWER",
            str(tower_file_id),
        )
        await db.commit()

    login = await sec_client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "RawViewPass!2026"},
    )
    assert login.status_code == 200
    cdr_response = await sec_client.get(
        f"/api/v1/cases/{case_id}/evidence/{cdr_file_id}/raw-rows",
        params={"page": 2, "limit": 1, "search": "target"},
    )
    assert cdr_response.status_code == 200, cdr_response.text
    cdr_page = cdr_response.json()
    assert cdr_page["headers"] == ["Calling Number", "Called Number", "Duration"]
    assert cdr_page["total_rows"] == 3
    assert cdr_page["matched_rows"] == 3
    assert cdr_page["rows"] == [
        {
            "source_row_num": 2,
            "source_line_num": 6,
            "raw_values": ["+918765432109", "Target Two", "00:45"],
            "normalized_values": {
                "a_party_norm": "+918765432109",
                "duration_sec": 45,
            },
        }
    ]

    cell_response = await sec_client.get(
        f"/api/v1/cases/{case_id}/evidence/{cell_file_id}/raw-rows"
    )
    assert cell_response.status_code == 200, cell_response.text
    cell_row = cell_response.json()["rows"][0]
    assert cell_row["source_line_num"] == 3
    assert cell_row["raw_values"] == ["404-11-1234-56789", "28.6139", "77.2090"]
    assert cell_row["normalized_values"]["cell_id_norm"] == "404-11-1234-56789"

    tower_response = await sec_client.get(
        f"/api/v1/cases/{case_id}/evidence/{tower_file_id}/raw-rows"
    )
    assert tower_response.status_code == 200, tower_response.text
    tower_page = tower_response.json()
    assert tower_page["headers"] == ["Event Time", "Subscriber ID", "Cell ID"]
    assert tower_page["rows"][0]["source_line_num"] == 3
    assert tower_page["rows"][0]["raw_values"] == [
        "2026-12-14T10:00:00Z",
        "+919123456789",
        "404-11-9988-77665",
    ]
    assert tower_page["rows"][0]["normalized_values"]["subscriber_id_norm"] == "+919123456789"

    async with _session_factory() as db:
        audit_events = (
            await db.execute(
                select(AuditLog).where(
                    AuditLog.action_type == "RAW_EVIDENCE_VIEWED",
                    AuditLog.actor_id == user_id,
                )
            )
        ).scalars().all()
    assert len(audit_events) == 3
    assert {event.context_json["file_id"] for event in audit_events} == {
        str(cdr_file_id),
        str(cell_file_id),
        str(tower_file_id),
    }


@pytest.mark.asyncio
async def test_totp_mfa_enrollment_login_and_disable(
    sec_client: AsyncClient, tmp_path, monkeypatch
):
    import time

    monkeypatch.setattr(settings, "VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "ENCRYPT_AT_REST", True)
    monkeypatch.setattr(settings, "STORAGE_ENCRYPTION_KEY", "d" * 64)

    username = f"mfa_user_{uuid.uuid4().hex[:8]}"
    async with _session_factory() as db:
        db.add(
            User(
                username=username,
                password_hash=hash_password("MfaPass!2026"),
                role="INVESTIGATOR",
                is_active=True,
                failed_attempts=0,
            )
        )
        await db.commit()

    assert (await sec_client.post("/api/v1/auth/login", json={"username": username, "password": "MfaPass!2026"})).status_code == 200
    setup_resp = await sec_client.post("/api/v1/auth/mfa/setup")
    assert setup_resp.status_code == 200
    secret = setup_resp.json()["secret"]
    assert setup_resp.json()["otpauth_uri"].startswith("otpauth://totp/")

    valid_code = _totp_at(secret, int(time.time()) // 30)
    verify_resp = await sec_client.post("/api/v1/auth/mfa/verify", json={"code": valid_code})
    assert verify_resp.status_code == 200
    assert verify_resp.json()["enabled"] is True

    await sec_client.post("/api/v1/auth/logout")

    # Login without code prompts MFA_REQUIRED
    missing_code = await sec_client.post("/api/v1/auth/login", json={"username": username, "password": "MfaPass!2026"})
    assert missing_code.status_code == 401
    assert missing_code.json()["detail"] == "MFA_REQUIRED"

    # Login with valid 6-digit code succeeds
    with_code = await sec_client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": "MfaPass!2026", "totp_code": valid_code},
    )
    assert with_code.status_code == 200

    # Disable MFA
    disable_resp = await sec_client.post("/api/v1/auth/mfa/disable", json={"code": valid_code})
    assert disable_resp.status_code == 200
    assert disable_resp.json()["enabled"] is False


async def _create_upload_case_and_login(
    sec_client: AsyncClient,
    case_prefix: str,
    role: str = "INVESTIGATOR",
) -> uuid.UUID:
    username = f"uploader_{uuid.uuid4().hex[:8]}"
    password = "UploadPass!2026"
    user_id = uuid.uuid4()
    case_id = uuid.uuid4()
    async with _session_factory() as db:
        db.add(
            User(
                user_id=user_id,
                username=username,
                password_hash=hash_password(password),
                role=role,
                is_active=True,
                failed_attempts=0,
            )
        )
        db.add(
            Case(
                case_id=case_id,
                case_number=f"{case_prefix}-{uuid.uuid4().hex[:8]}",
                title=f"{case_prefix} upload test",
                status="OPEN",
                created_by=user_id,
            )
        )
        await db.flush()
        db.add(CaseMember(case_id=case_id, user_id=user_id, case_role="ANALYST"))
        await db.commit()

    login = await sec_client.post(
        "/api/v1/auth/login",
        json={"username": username, "password": password},
    )
    assert login.status_code == 200
    return case_id


@pytest.mark.asyncio
@pytest.mark.parametrize("dataset_type", ["CDR", "IPDR", "TOWER"])
async def test_upload_rejects_non_telecom_csv_without_persisting(
    sec_client: AsyncClient,
    tmp_path,
    monkeypatch,
    dataset_type: str,
):
    vault_dir = tmp_path / "vault"
    duckdb_dir = tmp_path / "analytical"
    monkeypatch.setattr(settings, "VAULT_PATH", str(vault_dir))
    monkeypatch.setattr(settings, "DUCKDB_PATH", str(duckdb_dir))
    monkeypatch.setattr(settings, "ENCRYPT_AT_REST", True)

    case_id = await _create_upload_case_and_login(sec_client, "NON-TELECOM")
    nba_csv = (
        b"Name,Team,Number,Position,Age,Height,Weight,College,Salary\n"
        b"Avery Bradley,Boston Celtics,0,PG,25,6-2,180,Texas,7730337\n"
        b"Jae Crowder,Boston Celtics,99,SF,25,6-6,235,Marquette,6796117\n"
    )

    response = await sec_client.post(
        f"/api/v1/cases/{case_id}/evidence/upload",
        data={"dataset_type": dataset_type},
        files={"file": ("nba.csv", nba_csv, "text/csv")},
    )
    assert response.status_code == 422, response.text
    assert f"valid {dataset_type} telecom evidence" in response.json()["detail"]

    async with _session_factory() as db:
        evidence_rows = (
            await db.execute(select(EvidenceFile).where(EvidenceFile.case_id == case_id))
        ).scalars().all()
    assert evidence_rows == []
    assert not any(vault_dir.rglob("*"))
    parquet_dir = duckdb_dir / f"case_{case_id}"
    assert not parquet_dir.exists()


@pytest.mark.asyncio
async def test_upload_allows_unrecognized_headers_with_telecom_values(
    sec_client: AsyncClient, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "DUCKDB_PATH", str(tmp_path / "analytical"))
    monkeypatch.setattr(settings, "ENCRYPT_AT_REST", True)

    case_id = await _create_upload_case_and_login(sec_client, "REVIEW-MAP")
    unmapped_cdr = (
        b"ColA,ColB,ColC,ColD\n"
        b"+919876543210,+919811112222,2026-12-14 10:15:00,404-11-9988-77665\n"
    )

    response = await sec_client.post(
        f"/api/v1/cases/{case_id}/evidence/upload",
        data={"dataset_type": "CDR"},
        files={"file": ("operator-unknown-headers.csv", unmapped_cdr, "text/csv")},
    )
    assert response.status_code == 201, response.text
    assert response.json()["quality_summary"]["total_rows"] == 1


@pytest.mark.asyncio
async def test_suspect_profile_and_impossible_travel_endpoints(
    sec_client: AsyncClient, tmp_path, monkeypatch
):
    monkeypatch.setattr(settings, "VAULT_PATH", str(tmp_path / "vault"))
    monkeypatch.setattr(settings, "DUCKDB_PATH", str(tmp_path / "analytical"))
    monkeypatch.setattr(settings, "ENCRYPT_AT_REST", True)

    case_id = await _create_upload_case_and_login(sec_client, "SUSPECT-360", role="SUPERVISOR")
    sites_csv = (
        b"cell_id_norm,latitude,longitude,operator,site_address,source_provenance,verification_status,verified_date\n"
        b"CELL_DEL,28.6280,77.2190,Jio,Connaught Place Delhi,TSP_RECORD,VERIFIED,2026-12-01\n"
        b"CELL_MUM,19.0760,72.8777,Airtel,Nariman Point Mumbai,TSP_RECORD,VERIFIED,2026-12-01\n"
    )
    sites_resp = await sec_client.post(
        f"/api/v1/cases/{case_id}/cell-sites/import",
        files={"file": ("sites.csv", sites_csv, "text/csv")},
    )
    assert sites_resp.status_code == 201, sites_resp.text

    tower_csv = (
        b"subscriber_id,cell_id,event_time\n"
        b"+919876543210,CELL_DEL,2026-12-14T18:00:00Z\n"
        b"+919876543210,CELL_MUM,2026-12-14T18:20:00Z\n"
        b"+919876543210,CELL_DEL,2026-12-15T06:00:00Z\n"
    )
    upload_resp = await sec_client.post(
        f"/api/v1/cases/{case_id}/evidence/upload",
        data={"dataset_type": "TOWER"},
        files={"file": ("tower.csv", tower_csv, "text/csv")},
    )
    assert upload_resp.status_code == 201, upload_resp.text

    corr_resp = await sec_client.post(
        f"/api/v1/cases/{case_id}/analytics/correlations/run",
        json={"window_seconds": 60},
    )
    assert corr_resp.status_code == 200, corr_resp.text
    assert corr_resp.json()["inserted_count"] >= 1

    profile_resp = await sec_client.get(
        f"/api/v1/cases/{case_id}/analytics/suspect-profile",
        params={"subscriber_id": "+919876543210"},
    )
    assert profile_resp.status_code == 200, profile_resp.text
    body = profile_resp.json()
    assert body["summary"]["tower_count"] == 3
    assert body["night_base"]["total_hits"] == 2
    assert body["day_base"]["primary_tower"]["cell_id"] == "CELL_DEL"
    assert any(alert["rule_code"] == "IMPOSSIBLE_TRAVEL" for alert in body["correlation_alerts"])
