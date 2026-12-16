"""Build and atomically persist traceable PDF/XLSX report artifacts."""
from __future__ import annotations

import hashlib
import html
import json
import os
import platform
from pathlib import Path
import uuid
from typing import Any
from datetime import datetime
from zoneinfo import ZoneInfo

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from app.analytics.service import build_case_summary
from app.config import settings
from app.core.crypto import decrypt_at_rest, encrypt_at_rest
from app.core.report_signing import sign_manifest
from app.db.models import Case, CorrelationFinding, EvidenceFile

REPORT_LIMITATIONS = [
    "Analytical results are observations or investigative leads for qualified human review, not proof.",
    "Tower records indicate recorded cell associations and do not establish exact device coordinates.",
    "IP addresses and network endpoints may be shared or translated; attribution requires independent records.",
    "Retain and independently verify the original evidence files and chain-of-custody records.",
    "This generated certificate template requires review, completion, and signature by the responsible persons; it is not legal advice or a determination of statutory compliance.",
]


def build_report_manifest(
    case: Case,
    evidence_files: list[EvidenceFile],
    findings: list[CorrelationFinding],
    generated_by: uuid.UUID,
    generated_at: datetime,
    app_version: str,
    generated_by_username: str | None = None,
    evidence_sha512: dict[str, str] | None = None,
) -> dict[str, Any]:
    generated_ist = generated_at.astimezone(ZoneInfo("Asia/Kolkata"))
    manifest = {
        "report_schema": "TRACE-TEL-REPORT-1",
        "case": {
            "case_id": str(case.case_id),
            "case_number": case.case_number,
            "title": case.title,
            "status": case.status,
        },
        "generated_by": str(generated_by),
        "generated_by_username": generated_by_username,
        "generated_at_utc": generated_at.isoformat(),
        "app_version": app_version,
        "scope": "all evidence and correlation findings present at generation time",
        "evidence_files": [
            {
                "file_id": str(item.file_id),
                "original_filename": item.original_filename,
                "sha256_hash": item.sha256_hash,
                "sha512_hash": (evidence_sha512 or {}).get(str(item.file_id)),
                "dataset_type": item.dataset_type,
                "file_size_bytes": item.file_size_bytes,
                "uploaded_at": item.uploaded_at.isoformat(),
                "parser_version": item.parser_version,
                "total_rows": item.total_rows,
                "valid_rows": item.valid_rows,
                "duplicate_rows": item.duplicate_rows,
                "error_rows": item.error_rows,
            }
            for item in sorted(evidence_files, key=lambda record: str(record.file_id))
        ],
        "section_63_certificate_draft": {
            "title": "Bharatiya Sakshya Adhiniyam, 2023 — Section 63(4) Electronic Evidence Certificate (Draft)",
            "case_number": case.case_number,
            "system_hostname": platform.node(),
            "operating_system": platform.platform(),
            "application_version": app_version,
            "generated_at_utc": generated_at.isoformat(),
            "generated_at_ist": generated_ist.isoformat(),
            "evidence_digests": [
                {
                    "filename": item.original_filename,
                    "sha256": item.sha256_hash,
                    "sha512": (evidence_sha512 or {}).get(str(item.file_id)),
                }
                for item in sorted(evidence_files, key=lambda record: str(record.file_id))
            ],
            "declaration_template": (
                "Draft for completion by the responsible person(s): identify the electronic record, "
                "the manner of production, the device/system involved, and the applicable statutory "
                "conditions. Verify the current prescribed form and requirements with authorized legal counsel."
            ),
            "investigating_officer_signature": {
                "name": "",
                "designation": "",
                "signature": "",
                "date": "",
                "place": "",
            },
            "system_expert_signature": {
                "name": "",
                "qualification": "",
                "signature": "",
                "date": "",
                "place": "",
            },
            "completion_status": "DRAFT_REQUIRES_HUMAN_REVIEW",
        },
        "analytics_summary": build_case_summary(evidence_files),
        "correlation_findings": [
            {
                "finding_id": str(item.finding_id),
                "rule_code": item.rule_code,
                "rule_description": item.rule_description,
                "rule_params": item.rule_params_json,
                "primary_entity": item.primary_entity,
                "secondary_entity": item.secondary_entity,
                "confidence_note": item.confidence_note,
                "analyst_status": item.analyst_status,
                "analyst_note": item.analyst_note,
                "reviewed_by": str(item.reviewed_by) if item.reviewed_by else None,
                "reviewed_at": item.reviewed_at.isoformat() if item.reviewed_at else None,
                "source_refs": item.source_refs_json,
            }
            for item in sorted(findings, key=lambda record: str(record.finding_id))
        ],
        "limitations": REPORT_LIMITATIONS,
    }
    manifest["digital_signature"] = sign_manifest(manifest)
    return manifest


def build_report_bytes(
    report_type: str,
    manifest: dict[str, Any],
) -> bytes:
    if report_type == "PDF":
        from weasyprint import HTML

        return HTML(
            string=_render_pdf_html(manifest),
            url_fetcher=_deny_resource_fetch,
        ).write_pdf()
    if report_type == "XLSX":
        return _render_xlsx(manifest)
    raise ValueError(f"Unsupported report type: {report_type}")


def _deny_resource_fetch(url: str) -> dict[str, object]:
    raise ValueError("External resource loading is disabled for PDF reports.")


def write_report_atomic(
    report_id: uuid.UUID,
    case_id: uuid.UUID,
    report_type: str,
    content: bytes,
) -> tuple[str, str]:
    extension = report_type.lower()
    report_dir = Path(settings.REPORT_PATH) / f"case_{case_id}"
    report_dir.mkdir(parents=True, exist_ok=True)
    output_path = report_dir / f"{report_id}.{extension}"
    temporary_path = report_dir / f".{report_id}.{uuid.uuid4().hex}.tmp"
    if output_path.exists():
        raise FileExistsError("Report artifact path already exists.")

    expected_hash = hashlib.sha256(content).hexdigest()
    case_aad = str(case_id).encode("utf-8")
    stored_bytes = encrypt_at_rest(content, aad=case_aad)
    try:
        with temporary_path.open("xb") as artifact:
            artifact.write(stored_bytes)
            artifact.flush()
            os.fsync(artifact.fileno())
        readback = decrypt_at_rest(temporary_path.read_bytes(), aad=case_aad)
        if hashlib.sha256(readback).hexdigest() != expected_hash:
            raise OSError("Report artifact failed its post-write SHA-256 verification.")
        os.replace(temporary_path, output_path)
    except Exception as exc:
        try:
            temporary_path.unlink(missing_ok=True)
        except OSError as cleanup_error:
            exc.add_note(f"Failed to remove incomplete report artifact: {cleanup_error}")
        raise
    return str(output_path), expected_hash


def _render_pdf_html(manifest: dict[str, Any]) -> str:
    case = manifest["case"]
    summary = manifest["analytics_summary"]
    evidence_rows = "".join(
        "<tr>"
        f"<td>{html.escape(item['file_id'])}</td>"
        f"<td>{html.escape(item['original_filename'])}</td>"
        f"<td>{html.escape(item['dataset_type'] or 'UNKNOWN')}</td>"
        f"<td>{html.escape(item['sha256_hash'])}</td>"
        f"<td>{html.escape(item.get('sha512_hash') or 'Unavailable')}</td>"
        f"<td>{item['total_rows'] if item['total_rows'] is not None else 'Not processed'}</td>"
        "</tr>"
        for item in manifest["evidence_files"]
    )
    finding_rows = "".join(
        "<tr>"
        f"<td>{html.escape(item['finding_id'])}</td>"
        f"<td>{html.escape(item['rule_code'])}</td>"
        f"<td>{html.escape(item['rule_description'] or '')}<br><small>{html.escape(item['confidence_note'] or '')}</small></td>"
        f"<td>{html.escape(item['primary_entity'] or '')}</td>"
        f"<td>{html.escape(item['secondary_entity'] or '')}</td>"
        f"<td>{html.escape(item['analyst_status'])}</td>"
        f"<td>{html.escape(item['analyst_note'] or '')}</td>"
        f"<td>{html.escape(item['reviewed_by'] or '')}<br>{html.escape(item['reviewed_at'] or '')}</td>"
        f"<td>{html.escape(_source_reference_text(item['source_refs']))}</td>"
        "</tr>"
        for item in manifest["correlation_findings"]
    )
    limitation_items = "".join(
        f"<li>{html.escape(item)}</li>" for item in manifest["limitations"]
    )
    certificate = manifest["section_63_certificate_draft"]
    certificate_rows = "".join(
        "<tr>"
        f"<td>{html.escape(item['filename'])}</td>"
        f"<td>{html.escape(item.get('sha256') or 'Unavailable')}</td>"
        f"<td>{html.escape(item.get('sha512') or 'Unavailable')}</td>"
        "</tr>"
        for item in certificate["evidence_digests"]
    )
    signature = manifest["digital_signature"]
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><style>
@page {{ size: landscape; margin: 14mm; }}
body {{ font-family: sans-serif; color: #172033; font-size: 9pt; }}
h1, h2 {{ color: #16395b; }}
table {{ border-collapse: collapse; width: 100%; margin-bottom: 18px; }}
th, td {{ border: 1px solid #8794a5; padding: 5px; text-align: left; word-break: break-word; }}
th {{ background: #e8eef5; }}
.notice {{ border: 1px solid #a35400; background: #fff4e5; padding: 8px; }}
small {{ color: #4b5563; }}
</style></head>
<body>
<h1>TRACE-TEL Enterprise Forensic Suite • v{html.escape(manifest['app_version'])}</h1>
<p><b>Case:</b> {html.escape(case['case_number'])} — {html.escape(case['title'])}<br>
<b>Case ID:</b> {html.escape(case['case_id'])}<br>
<b>Generated (UTC):</b> {html.escape(manifest['generated_at_utc'])}<br>
<b>Generated by:</b> {html.escape(str(manifest.get('generated_by_username') or manifest['generated_by']))}<br>
<b>Report schema:</b> {html.escape(manifest['report_schema'])}</p>
<p class="notice">Decision-support output. Findings require qualified human review and independent corroboration.</p>
<h2>Record summary</h2>
<p>Evidence files: {summary['evidence_files']}; rows: {summary['quality_totals']['rows']};
valid rows: {summary['quality_totals']['valid_rows']};
duplicate rows: {summary['quality_totals']['duplicate_rows']};
rows with validation errors: {summary['quality_totals']['error_rows']}.</p>
<h2>Evidence manifest</h2>
<table><thead><tr><th>File ID</th><th>Original name</th><th>Dataset</th><th>SHA-256</th><th>SHA-512</th><th>Rows</th></tr></thead>
<tbody>{evidence_rows}</tbody></table>
<h2>{html.escape(certificate['title'])}</h2>
<p><b>Certificate status:</b> DRAFT — requires completion and authorized review.<br>
<b>System hostname:</b> {html.escape(certificate['system_hostname'])}<br>
<b>Operating system:</b> {html.escape(certificate['operating_system'])}<br>
<b>Application version:</b> {html.escape(certificate['application_version'])}<br>
<b>Generation time (UTC):</b> {html.escape(certificate['generated_at_utc'])}<br>
<b>Generation time (IST):</b> {html.escape(certificate['generated_at_ist'])}</p>
<p>{html.escape(certificate['declaration_template'])}</p>
<table><thead><tr><th>Evidence file</th><th>SHA-256</th><th>SHA-512</th></tr></thead>
<tbody>{certificate_rows}</tbody></table>
<p><b>Investigating Officer — name/designation/signature/date/place:</b> ______________________________</p>
<p><b>System / Forensic Expert — name/qualification/signature/date/place:</b> ______________________________</p>
<h2>Correlation leads ({len(manifest['correlation_findings'])})</h2>
<table><thead><tr><th>Finding ID</th><th>Rule</th><th>Rule description / confidence</th><th>Primary</th><th>Secondary</th><th>Review status</th><th>Analyst note</th><th>Reviewer / time</th><th>Source references</th></tr></thead>
<tbody>{finding_rows}</tbody></table>
<h2>Limitations and cautions</h2><ul>{limitation_items}</ul>
<p><small>Ed25519 manifest signature key fingerprint (SHA-256): {html.escape(signature['key_fingerprint_sha256'])}<br>
Signed manifest digest: {html.escape(signature['payload_sha256'])}<br>
Application version: {html.escape(manifest['app_version'])}. Verify the detached artifact signature through the report verification endpoint.</small></p>
</body></html>"""


def _source_reference_text(value: Any) -> str:
    references: list[str] = []

    def collect(item: Any) -> None:
        if isinstance(item, dict):
            file_id = item.get("file_id")
            row_num = item.get("source_row_num", item.get("row"))
            if file_id is not None and row_num is not None:
                references.append(f"File {str(file_id)[:12]} • Row #{row_num}")
            else:
                for child in item.values():
                    collect(child)
        elif isinstance(item, list):
            for child in item:
                collect(child)

    collect(value)
    return "; ".join(dict.fromkeys(references)) or "No source references"


def _safe_spreadsheet_value(value: Any) -> Any:
    if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
        return "'" + value
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)
    return value


def _render_xlsx(manifest: dict[str, Any]) -> bytes:
    workbook = Workbook()
    summary_sheet = workbook.active
    summary_sheet.title = "Summary"
    summary = manifest["analytics_summary"]
    summary_sheet.append([f"TRACE-TEL Enterprise Forensic Suite • v{manifest['app_version']}"])
    summary_sheet.append(["Report schema", manifest["report_schema"]])
    summary_sheet.append(["Case number", _safe_spreadsheet_value(manifest["case"]["case_number"])])
    summary_sheet.append(["Case title", _safe_spreadsheet_value(manifest["case"]["title"])])
    summary_sheet.append(["Case ID", manifest["case"]["case_id"]])
    summary_sheet.append(["Generated UTC", manifest["generated_at_utc"]])
    summary_sheet.append(
        [
            "Generated by",
            _safe_spreadsheet_value(
                manifest.get("generated_by_username") or manifest["generated_by"]
            ),
        ]
    )
    summary_sheet.append(["Application version", manifest["app_version"]])
    summary_sheet.append(
        [
            "Ed25519 manifest signing key fingerprint",
            manifest["digital_signature"]["key_fingerprint_sha256"],
        ]
    )
    summary_sheet.append(["Evidence files", summary["evidence_files"]])
    for key, value in summary["quality_totals"].items():
        summary_sheet.append([key.replace("_", " ").title(), value])
    summary_sheet.append(["Limitations"])
    for limitation in manifest["limitations"]:
        summary_sheet.append([limitation])

    evidence_sheet = workbook.create_sheet("Evidence")
    evidence_headers = [
        "file_id",
        "original_filename",
        "dataset_type",
        "sha256_hash",
        "sha512_hash",
        "file_size_bytes",
        "uploaded_at",
        "parser_version",
        "total_rows",
        "valid_rows",
        "duplicate_rows",
        "error_rows",
    ]
    evidence_sheet.append(evidence_headers)
    for item in manifest["evidence_files"]:
        evidence_sheet.append(
            [_safe_spreadsheet_value(item.get(key)) for key in evidence_headers]
        )

    certificate = manifest["section_63_certificate_draft"]
    certificate_sheet = workbook.create_sheet("Section 63 Certificate")
    certificate_sheet.append([certificate["title"]])
    certificate_sheet.append(["Status", certificate["completion_status"]])
    certificate_sheet.append(["Case number", certificate["case_number"]])
    certificate_sheet.append(["System hostname", certificate["system_hostname"]])
    certificate_sheet.append(["Operating system", certificate["operating_system"]])
    certificate_sheet.append(["Application version", certificate["application_version"]])
    certificate_sheet.append(["Generated UTC", certificate["generated_at_utc"]])
    certificate_sheet.append(["Generated IST", certificate["generated_at_ist"]])
    certificate_sheet.append(["Declaration template", certificate["declaration_template"]])
    certificate_sheet.append(["Investigating Officer — name/designation/signature/date/place", ""])
    certificate_sheet.append(["System / Forensic Expert — name/qualification/signature/date/place", ""])
    certificate_sheet.append(["Evidence filename", "SHA-256", "SHA-512"])
    for item in certificate["evidence_digests"]:
        certificate_sheet.append(
            [
                _safe_spreadsheet_value(item["filename"]),
                item.get("sha256") or "",
                item.get("sha512") or "",
            ]
        )

    finding_sheet = workbook.create_sheet("Findings")
    finding_headers = [
        "finding_id",
        "rule_code",
        "rule_description",
        "confidence_note",
        "primary_entity",
        "secondary_entity",
        "analyst_status",
        "analyst_note",
        "reviewed_by",
        "reviewed_at",
        "source_refs",
    ]
    finding_sheet.append(finding_headers)
    for item in manifest["correlation_findings"]:
        finding_sheet.append(
            [_safe_spreadsheet_value(item.get(key)) for key in finding_headers]
        )

    manifest_sheet = workbook.create_sheet("Manifest")
    manifest_sheet.append(["record_type", "record_id", "part", "parts", "json_chunk"])
    manifest_records = [
        ("report", manifest["report_schema"], manifest),
        ("case", manifest["case"]["case_id"], manifest["case"]),
        ("analytics", "summary", manifest["analytics_summary"]),
    ]
    manifest_records.extend(
        ("evidence", item["file_id"], item) for item in manifest["evidence_files"]
    )
    manifest_records.extend(
        ("finding", item["finding_id"], item)
        for item in manifest["correlation_findings"]
    )
    manifest_records.extend(
        ("limitation", str(index + 1), {"text": item})
        for index, item in enumerate(manifest["limitations"])
    )
    for record_type, record_id, record in manifest_records:
        serialized = json.dumps(record, ensure_ascii=False, sort_keys=True, default=str)
        chunks = [
            serialized[index : index + 14_000]
            for index in range(0, len(serialized), 14_000)
        ] or [""]
        for part_number, chunk in enumerate(chunks, start=1):
            manifest_sheet.append(
                [record_type, record_id, part_number, len(chunks), chunk]
            )

    for sheet in workbook.worksheets:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="16395B")
            cell.alignment = Alignment(wrap_text=True, vertical="top")
        for column_cells in sheet.columns:
            column_letter = column_cells[0].column_letter
            width = min(
                60,
                max(
                    12,
                    max(len(str(cell.value or "")) for cell in column_cells[:100]) + 2,
                ),
            )
            sheet.column_dimensions[column_letter].width = width

    from io import BytesIO

    output = BytesIO()
    workbook.save(output)
    return output.getvalue()
