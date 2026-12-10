from __future__ import annotations

from datetime import datetime, timezone
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
import uuid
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


def test_xlsx_escapes_formula_cells_and_includes_traceability_manifest():
    _, evidence, _, manifest = _report_inputs()

    content = _render_xlsx(manifest)
    workbook = load_workbook(BytesIO(content), read_only=True, data_only=False)

    assert workbook.sheetnames == ["Summary", "Evidence", "Findings", "Manifest"]
    assert workbook["Evidence"]["D2"].value == evidence.sha256_hash
    assert workbook["Findings"]["E2"].value.startswith("'=")
    manifest_rows = list(workbook["Manifest"].iter_rows(values_only=True))
    evidence_manifest = "".join(
        row[4] for row in manifest_rows[1:] if row[0] == "evidence"
    )
    assert evidence.sha256_hash in evidence_manifest
    workbook.close()


def test_pdf_html_escapes_untrusted_case_text_and_prints_limitations():
    _, _, _, manifest = _report_inputs()

    rendered = _render_pdf_html(manifest)

    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered
    assert all(limitation in rendered for limitation in REPORT_LIMITATIONS)


def test_report_write_is_atomic_and_returns_the_content_digest(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "REPORT_PATH", str(tmp_path))
    report_id = uuid.uuid4()
    case_id = uuid.uuid4()
    content = b"report contents"

    path, digest = write_report_atomic(report_id, case_id, "PDF", content)

    assert Path(path).read_bytes() == content
    assert digest == sha256(content).hexdigest()

    with pytest.raises(FileExistsError):
        write_report_atomic(report_id, case_id, "PDF", b"replacement")


@pytest.mark.asyncio
async def test_report_api_scopes_access_and_rejects_tampered_artifacts(
    report_client: AsyncClient,
    tmp_path,
    monkeypatch,
):
    from app.api.v1 import reports as reports_api
    from app.core.security import hash_password

    monkeypatch.setattr(settings, "REPORT_PATH", str(tmp_path))
    monkeypatch.setattr(
        reports_api,
        "build_report_bytes",
        lambda report_type, manifest: b"controlled test report",
    )
    owner_id = uuid.uuid4()
    outsider_id = uuid.uuid4()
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
    async with _session_factory() as session:
        session.add_all([owner, outsider])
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
            sha256_hash="1" * 64,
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

    listed = await report_client.get(f"/api/v1/cases/{case_id}/reports")
    assert listed.status_code == 200
    assert listed.json()[0]["report_sha256"] == sha256(b"controlled test report").hexdigest()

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
