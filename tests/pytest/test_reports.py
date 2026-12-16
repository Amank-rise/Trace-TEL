from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import uuid
import zipfile
from typing import AsyncGenerator
from unittest.mock import patch

from openpyxl import load_workbook
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.db.base import Base
from app.db.models import (
    Case,
    CaseMember,
    CellSiteReference,
    EvidenceFile,
    ParserTemplate,
    User,
)
from app.reports.service import (
    REPORT_LIMITATIONS,
    _render_pdf_html,
    _render_xlsx,
    build_report_manifest,
    write_report_atomic,
)
from app.core.report_signing import sign_bytes, verify_signature

_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
_session_factory = async_sessionmaker(
    _engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


@pytest_asyncio.fixture(scope="module", autouse=True)
async def setup_report_database():
    async with _engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    yield
    async with _engine.begin() as connection:
        await connection.run_sync(Base.metadata.drop_all)
    await _engine.dispose()


async def _report_test_db() -> AsyncGenerator[AsyncSession, None]:
    async with _session_factory() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


@pytest_asyncio.fixture
async def report_client():
    from app.api.v1 import reports as reports_api
    from app.api.v1 import cases as cases_api
    from app.db.session import get_db
    from app.main import app

    previous_overrides = app.dependency_overrides.copy()
    app.dependency_overrides[get_db] = _report_test_db
    original_execute = AsyncSession.execute

    async def execute_without_postgres_lock(self, statement, parameters=None, **kwargs):
        if "pg_advisory_xact_lock" in str(statement):
            from unittest.mock import MagicMock

            return MagicMock()
        return await original_execute(self, statement, parameters, **kwargs)

    try:
        with patch.object(AsyncSession, "execute", new=execute_without_postgres_lock):
            async with AsyncClient(
                transport=ASGITransport(app=app),
                base_url="https://testserver",
                headers={"Origin": "http://localhost:3000"},
            ) as client:
                yield client
    finally:
        app.dependency_overrides.clear()
        app.dependency_overrides.update(previous_overrides)


def _report_inputs():
    case = SimpleNamespace(
        case_id=uuid.uuid4(),
        case_number="CASE-7",
        title="<script>alert(1)</script>",
        status="OPEN",
    )
    evidence = SimpleNamespace(
        file_id=uuid.uuid4(),
        original_filename="source.csv",
        sha256_hash="a" * 64,
        dataset_type="CDR",
        file_size_bytes=128,
        uploaded_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
        parser_version="test-parser",
        total_rows=3,
        valid_rows=2,
        duplicate_rows=1,
        error_rows=0,
    )
    finding = SimpleNamespace(
        finding_id=uuid.uuid4(),
        rule_code="COMMON_CONTACT_BRIDGE",
        rule_description="Two records share a contact; validate independently.",
        rule_params_json={"window_seconds": 300},
        primary_entity="=HYPERLINK(\"https://example.invalid\")",
        secondary_entity="SUB-2",
        confidence_note="Candidate lead only.",
        analyst_status="UNVERIFIED",
        analyst_note=None,
        reviewed_by=None,
        reviewed_at=None,
        source_refs_json={"evidence": [{"file_id": str(evidence.file_id), "row": 1}]},
    )
    manifest = build_report_manifest(
        case=case,
        evidence_files=[evidence],
        findings=[finding],
        generated_by=uuid.uuid4(),
        generated_at=datetime(2024, 1, 2, tzinfo=timezone.utc),
        app_version="test",
    )
    return case, evidence, finding, manifest


def test_xlsx_escapes_formula_cells_and_includes_traceability_manifest(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "REPORT_SIGNING_KEY_PATH", str(tmp_path / "signing.pem"))
    _, evidence, _, manifest = _report_inputs()

    content = _render_xlsx(manifest)
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=False)

    assert workbook.sheetnames == ["Summary", "Evidence", "Section 63 Certificate", "Findings", "Manifest"]
    assert workbook["Evidence"]["D2"].value == evidence.sha256_hash
    assert workbook["Findings"]["E2"].value.startswith("'=")
    manifest_rows = list(workbook["Manifest"].iter_rows(values_only=True))
    evidence_manifest = "".join(
        row[4] for row in manifest_rows[1:] if row[0] == "evidence"
    )
    assert evidence.sha256_hash in evidence_manifest
    assert "DRAFT_REQUIRES_HUMAN_REVIEW" in str(
        workbook["Section 63 Certificate"]["B2"].value
    )
    assert manifest["digital_signature"]["algorithm"] == "Ed25519"
    workbook.close()


def test_pdf_html_escapes_untrusted_case_text_and_prints_limitations(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "REPORT_SIGNING_KEY_PATH", str(tmp_path / "signing.pem"))
    _, _, _, manifest = _report_inputs()

    rendered = _render_pdf_html(manifest)

    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered
    assert all(limitation in rendered for limitation in REPORT_LIMITATIONS)
    assert "Section 63(4)" in rendered
    assert "SHA-512" in rendered
    assert "prototype" not in rendered.lower()


def test_report_write_is_atomic_and_returns_the_content_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "REPORT_PATH", str(tmp_path))
    monkeypatch.setattr(settings, "REPORT_SIGNING_KEY_PATH", str(tmp_path / "keys" / "signing.pem"))
    report_id = uuid.uuid4()
    case_id = uuid.uuid4()
    content = b"report contents"

    path, digest = write_report_atomic(report_id, case_id, "PDF", content)

    assert Path(path).read_bytes() == content
    assert digest == sha256(content).hexdigest()

    with pytest.raises(FileExistsError):
        write_report_atomic(report_id, case_id, "PDF", b"replacement")


def test_ed25519_signature_rejects_modified_payload_and_untrusted_key(tmp_path, monkeypatch):
    key_path = tmp_path / "trusted.pem"
    monkeypatch.setattr(settings, "REPORT_SIGNING_KEY_PATH", str(key_path))
    payload = b"sealed report bytes"
    signature = sign_bytes(payload)

    assert verify_signature(
        payload,
        signature,
        signature["key_fingerprint_sha256"],
    )
    assert not verify_signature(
        payload + b" altered",
        signature,
        signature["key_fingerprint_sha256"],
    )
    assert not verify_signature(payload, signature, "0" * 64)


@pytest.mark.asyncio
async def test_report_api_scopes_access_and_rejects_tampered_artifacts(
    report_client: AsyncClient,
    tmp_path,
    monkeypatch,
):
    from app.api.v1 import cases as cases_api
    from app.api.v1 import auth as auth_api
    from app.api.v1 import reports as reports_api
    from app.core.security import hash_password

    monkeypatch.setattr(settings, "REPORT_PATH", str(tmp_path))
    monkeypatch.setattr(
        settings,
        "REPORT_SIGNING_KEY_PATH",
        str(tmp_path / "keys" / "signing.pem"),
    )
    monkeypatch.setattr(reports_api, "read_vault_bytes", lambda *_: b"original evidence")
    monkeypatch.setattr(
        reports_api,
        "build_report_bytes",
        lambda report_type, manifest: b"controlled test report",
    )
    owner_id = uuid.uuid4()
    outsider_id = uuid.uuid4()
    auditor_id = uuid.uuid4()
    viewer_id = uuid.uuid4()
    owner = User(
        user_id=owner_id,
        username=f"report_owner_{uuid.uuid4().hex[:8]}",
        password_hash=hash_password("ReportPassword123!"),
        role="INVESTIGATOR",
        is_active=True,
        failed_attempts=0,
    )
    outsider = User(
        user_id=outsider_id,
        username=f"report_outsider_{uuid.uuid4().hex[:8]}",
        password_hash=hash_password("ReportPassword456!"),
        role="INVESTIGATOR",
        is_active=True,
        failed_attempts=0,
    )
    auditor = User(
        user_id=auditor_id,
        username=f"report_auditor_{uuid.uuid4().hex[:8]}",
        password_hash=hash_password("ReportPassword789!"),
        role="AUDITOR",
        is_active=True,
        failed_attempts=0,
    )
    viewer = User(
        user_id=viewer_id,
        username=f"report_viewer_{uuid.uuid4().hex[:8]}",
        password_hash=hash_password("ReportPassword654!"),
        role="INVESTIGATOR",
        is_active=True,
        failed_attempts=0,
    )
    supervisor = User(
        user_id=uuid.uuid4(),
        username=f"report_supervisor_{uuid.uuid4().hex[:8]}",
        password_hash=hash_password("ReportPassword987!"),
        role="SUPERVISOR",
        is_active=True,
        failed_attempts=0,
    )
    monkeypatch.setattr(cases_api, "read_vault_bytes", lambda *_: b"original evidence")
    monkeypatch.setattr(auth_api, "check_rate_limit", lambda *args, **kwargs: True)
    async with _session_factory() as session:
        session.add_all([owner, outsider, auditor, viewer, supervisor])
        await session.flush()
        case = Case(
            case_number=f"RPT-{uuid.uuid4().hex[:8]}",
            title="Report test",
            status="OPEN",
            created_by=owner.user_id,
        )
        session.add(case)
        await session.flush()
        session.add(
            CaseMember(
                case_id=case.case_id,
                user_id=owner.user_id,
                case_role="LEAD",
            )
        )
        session.add(
            CaseMember(
                case_id=case.case_id,
                user_id=auditor.user_id,
                case_role="VIEWER",
            )
        )
        session.add(
            CaseMember(
                case_id=case.case_id,
                user_id=viewer.user_id,
                case_role="VIEWER",
            )
        )
        other_case = Case(
            case_number=f"RPT-{uuid.uuid4().hex[:8]}",
            title="Other report test",
            status="OPEN",
            created_by=outsider.user_id,
        )
        session.add(other_case)
        await session.flush()
        session.add(
            CaseMember(
                case_id=other_case.case_id,
                user_id=outsider.user_id,
                case_role="LEAD",
            )
        )
        template = ParserTemplate(
            template_name="Owner CDR layout",
            operator_name="Operator A",
            dataset_type="CDR",
            header_row_index=0,
            delimiter=",",
            column_mapping_json={"Calling Number": "a_party"},
            timezone_default="Asia/Kolkata",
            created_by=owner.user_id,
        )
        session.add(template)
        owner_source = EvidenceFile(
            file_id=uuid.uuid4(),
            case_id=case.case_id,
            original_filename="owner-cell-sites.csv",
            file_size_bytes=10,
            sha256_hash=sha256(b"original evidence").hexdigest(),
            vault_storage_path=str(tmp_path / "owner-cell-sites.csv"),
            dataset_type="CELL_SITE",
            uploaded_by=owner.user_id,
        )
        outsider_source = EvidenceFile(
            file_id=uuid.uuid4(),
            case_id=other_case.case_id,
            original_filename="outsider-cell-sites.csv",
            file_size_bytes=10,
            sha256_hash="2" * 64,
            vault_storage_path=str(tmp_path / "outsider-cell-sites.csv"),
            dataset_type="CELL_SITE",
            uploaded_by=outsider.user_id,
        )
        session.add_all([owner_source, outsider_source])
        await session.flush()
        session.add_all(
            [
                CellSiteReference(
                    cell_id_norm="CELL-OWNER",
                    source_evidence_file_id=owner_source.file_id,
                    latitude=19.0,
                    longitude=72.0,
                    source_provenance="OWNER CASE",
                    verification_status="UNVERIFIED",
                ),
                CellSiteReference(
                    cell_id_norm="CELL-OUTSIDER",
                    source_evidence_file_id=outsider_source.file_id,
                    latitude=20.0,
                    longitude=73.0,
                    source_provenance="OTHER CASE",
                    verification_status="UNVERIFIED",
                ),
            ]
        )
        await session.commit()
        case_id = case.case_id
        owner_username = owner.username
        outsider_username = outsider.username
        auditor_username = auditor.username
        viewer_username = viewer.username

    response = await report_client.post(
        "/api/v1/auth/login",
        json={"username": owner_username, "password": "ReportPassword123!"},
    )
    assert response.status_code == 200
    templates = await report_client.get(
        f"/api/v1/cases/{case_id}/parser-templates",
        params={"dataset_type": "CDR"},
    )
    assert templates.status_code == 200
    assert [item["template_name"] for item in templates.json()] == ["Owner CDR layout"]
    cell_sites = await report_client.get(f"/api/v1/cases/{case_id}/cell-sites")
    assert cell_sites.status_code == 200
    assert [item["cell_id_norm"] for item in cell_sites.json()["items"]] == ["CELL-OWNER"]
    generated = await report_client.post(
        f"/api/v1/cases/{case_id}/reports",
        json={"report_type": "PDF"},
    )
    assert generated.status_code == 201, generated.text
    report = generated.json()
    assert "storage_path" not in report
    assert "manifest_json" not in report
    assert report["has_digital_signature"] is True
    assert report["has_artifact_signature"] is True
    verified = await report_client.get(
        f"/api/v1/cases/{case_id}/reports/{report['report_id']}/verify-signature"
    )
    assert verified.status_code == 200
    assert verified.json()["verified"] is True
    supervisor_login = await report_client.post(
        "/api/v1/auth/login",
        json={"username": supervisor.username, "password": "ReportPassword987!"},
    )
    assert supervisor_login.status_code == 200
    backup = await report_client.post(
        f"/api/v1/cases/{case_id}/backup",
        json={"password": "A-long-backup-password-123!"},
    )
    assert backup.status_code == 200
    assert backup.headers["content-type"] == "application/vnd.trace-tel.encrypted-backup"
    magic = b"TRACE-TEL-BACKUP-1"
    assert backup.content.startswith(magic)
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

    salt_start = len(magic)
    salt = backup.content[salt_start : salt_start + 16]
    nonce_start = salt_start + len(salt)
    nonce = backup.content[nonce_start : nonce_start + 12]
    ciphertext = backup.content[nonce_start + len(nonce) :]
    backup_key = Scrypt(salt=salt, length=32, n=2**15, r=8, p=1).derive(
        b"A-long-backup-password-123!"
    )
    plaintext = AESGCM(backup_key).decrypt(nonce, ciphertext, magic)
    with zipfile.ZipFile(BytesIO(plaintext)) as archive:
        names = archive.namelist()
        evidence_name = next(name for name in names if name.startswith("evidence/"))
        assert archive.read(evidence_name) == b"original evidence"
        assert "metadata/case.json" in names
        assert "audit/case-audit-slice.json" in names
    sidecar = await report_client.get(
        f"/api/v1/cases/{case_id}/reports/{report['report_id']}/signature"
    )
    assert sidecar.status_code == 200
    auditor_login = await report_client.post(
        "/api/v1/auth/login",
        json={"username": auditor_username, "password": "ReportPassword789!"},
    )
    assert auditor_login.status_code == 200
    auditor_report_list = await report_client.get(
        f"/api/v1/cases/{case_id}/reports"
    )
    assert auditor_report_list.status_code == 200
    assert "manifest_json" not in auditor_report_list.json()[0]
    assert auditor_report_list.json()[0]["has_artifact_signature"] is True
    uploaded_verification = await report_client.post(
        "/api/v1/audit/verify-report",
        files={
            "report_file": ("report.pdf", b"controlled test report", "application/pdf"),
            "signature_file": ("report.sig.json", sidecar.content, "application/json"),
        },
    )
    assert uploaded_verification.status_code == 200
    assert uploaded_verification.json()["verified"] is True
    viewer_login = await report_client.post(
        "/api/v1/auth/login",
        json={"username": viewer_username, "password": "ReportPassword654!"},
    )
    assert viewer_login.status_code == 200
    denied_report_generation = await report_client.post(
        f"/api/v1/cases/{case_id}/reports",
        json={"report_type": "PDF"},
        params={"min_role": "VIEWER"},
    )
    assert denied_report_generation.status_code == 403
    denied_mapping_preview = await report_client.get(
        f"/api/v1/cases/{case_id}/evidence/{owner_source.file_id}/mapping-preview",
        params={"min_role": "VIEWER"},
    )
    assert denied_mapping_preview.status_code == 403
    tampered_upload = await report_client.post(
        "/api/v1/audit/verify-report",
        files={
            "report_file": ("report.pdf", b"altered report", "application/pdf"),
            "signature_file": ("report.sig.json", sidecar.content, "application/json"),
        },
    )
    assert tampered_upload.status_code == 200
    assert tampered_upload.json()["verified"] is False
    owner_login = await report_client.post(
        "/api/v1/auth/login",
        json={"username": owner_username, "password": "ReportPassword123!"},
    )
    assert owner_login.status_code == 200

    listed = await report_client.get(f"/api/v1/cases/{case_id}/reports")
    assert listed.status_code == 200
    assert listed.json()[0]["report_sha256"] == sha256(b"controlled test report").hexdigest()
    assert "manifest_json" not in listed.json()[0]
    assert listed.json()[0]["has_digital_signature"] is True

    downloaded = await report_client.get(report["download_url"])
    assert downloaded.status_code == 200
    assert downloaded.content == b"controlled test report"

    def unavailable_pdf(report_type, manifest):
        raise OSError("Native PDF libraries are unavailable.")

    monkeypatch.setattr(reports_api, "build_report_bytes", unavailable_pdf)
    unavailable = await report_client.post(
        f"/api/v1/cases/{case_id}/reports",
        json={"report_type": "PDF"},
    )
    assert unavailable.status_code == 503
    assert len((await report_client.get(f"/api/v1/cases/{case_id}/reports")).json()) == 1

    outsider_login = await report_client.post(
        "/api/v1/auth/login",
        json={"username": outsider_username, "password": "ReportPassword456!"},
    )
    assert outsider_login.status_code == 200
    denied = await report_client.get(report["download_url"])
    assert denied.status_code == 403
    denied_cell_sites = await report_client.get(
        f"/api/v1/cases/{case_id}/cell-sites"
    )
    assert denied_cell_sites.status_code == 403

    stored_path = (
        Path(tmp_path)
        / f"case_{case_id}"
        / f"{report['report_id']}.pdf"
    )
    stored_path.write_bytes(b"tampered report")
    owner_login = await report_client.post(
        "/api/v1/auth/login",
        json={"username": owner_username, "password": "ReportPassword123!"},
    )
    assert owner_login.status_code == 200
    tampered = await report_client.get(report["download_url"])
    assert tampered.status_code == 500
    assert tampered.json()["detail"] == "Report artifact integrity verification failed."
    tampered_verification = await report_client.get(
        f"/api/v1/cases/{case_id}/reports/{report['report_id']}/verify-signature"
    )
    assert tampered_verification.status_code == 200
    assert tampered_verification.json()["verified"] is False
