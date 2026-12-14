"""Tests for at-rest encryption, JWT revocation, IP rate limiting, and security headers."""
from __future__ import annotations

import hashlib
import io
import uuid
from contextlib import asynccontextmanager
from typing import AsyncGenerator
from unittest.mock import MagicMock, patch

import polars as pl
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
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
from app.db.base import Base
from app.db.models import Case, CaseMember, CorrelationFinding, Report, User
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
            ) as client:
                yield client
    finally:
        clear_rate_limits()
        clear_revoked_tokens()
        app.dependency_overrides.clear()
        app.dependency_overrides.update(prev)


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
