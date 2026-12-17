"""
TRACE-TEL — Demo case generation route.

POST /api/v1/demo/generate  (SUPERVISOR+ role required)

Runs the SyntheticCaseGenerator in a thread-pool executor (non-blocking),
creates a new Case in the database, and logs a DEMO_GENERATED audit event.
Returns the generated file names and the new case_id.
"""
from __future__ import annotations

import asyncio
import hashlib
import sys
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.evidence import _load_dataframe
from app.core.audit import log_event
from app.core.rbac import require_min_role
from app.db.models import Case, CaseMember, CellSiteReference, User
from app.db.session import get_db
from app.ingestion.cell_site import normalize_cell_site_rows
from app.ingestion.fuzzy_mapper import map_columns
from app.ingestion.normaliser import normalise_dataframe
from app.ingestion.parquet_writer import write_parquet
from app.ingestion.preamble_detector import detect_header_row
from app.ingestion.vault_writer import write_to_vault

router = APIRouter(prefix="/api/v1/demo", tags=["Demo"])

# ---------------------------------------------------------------------------
# Resolve generator script location
# ---------------------------------------------------------------------------
_BACKEND_ROOT = Path(__file__).parent.parent.parent.parent  # trace-tel/backend/
_GENERATOR_SCRIPT = _BACKEND_ROOT / "scripts" / "generate_synthetic_case.py"
_DEFAULT_OUTPUT_DIR = str(_BACKEND_ROOT / "data" / "synthetic")

# Add the scripts directory to sys.path so the module can be imported
_SCRIPTS_DIR = str(_BACKEND_ROOT / "scripts")
if _SCRIPTS_DIR not in sys.path:
    sys.path.insert(0, _SCRIPTS_DIR)


# ---------------------------------------------------------------------------
# Request / Response schemas
# ---------------------------------------------------------------------------

class DemoGenerateRequest(BaseModel):
    volume: str = "small"      # small | medium | large
    seed: int = 42
    auto_ingest: bool = False


class DemoGenerateResponse(BaseModel):
    case_id: str
    case_number: str
    title: str
    output_files: dict[str, str]
    record_counts: dict[str, int]


# ---------------------------------------------------------------------------
# Helper — run generator in thread pool
# ---------------------------------------------------------------------------

def _run_generator_sync(volume: str, seed: int) -> dict[str, Any]:
    """
    Blocking function executed in a thread pool.
    Returns a dict with output file paths and row counts.
    """
    # Import here (inside thread) to keep module-level namespace clean
    from generate_synthetic_case import SyntheticCaseGenerator  # type: ignore[import]

    gen = SyntheticCaseGenerator(
        volume=volume,
        seed=seed,
        output_dir=_DEFAULT_OUTPUT_DIR,
    )
    output_paths = gen.generate()

    # Count rows from the internal data for reporting
    # Re-run generate() is expensive; compute from file sizes as proxy
    record_counts: dict[str, int] = {}
    for key, path in output_paths.items():
        try:
            p = Path(path)
            if p.suffix == ".csv":
                with open(p, "r", encoding="utf-8") as fh:
                    # count non-header lines (handle both comma and pipe delimiters)
                    record_counts[key] = sum(1 for _ in fh) - 1
            elif p.suffix == ".xlsx":
                import openpyxl
                wb = openpyxl.load_workbook(path, read_only=True)
                total = 0
                for ws in wb.worksheets:
                    # subtract 7 (6 preamble + 1 header)
                    total += max(0, ws.max_row - 7)
                record_counts[key] = total
        except Exception:
            record_counts[key] = -1

    return {"output_paths": output_paths, "record_counts": record_counts}


# ---------------------------------------------------------------------------
# POST /api/v1/demo/generate
# ---------------------------------------------------------------------------

@router.post(
    "/generate",
    response_model=DemoGenerateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Generate synthetic 'Operation Midnight' demo case (SUPERVISOR+)",
    description=(
        "Runs the SyntheticCaseGenerator in a background thread, creates a demo "
        "investigation case in the database, and returns generated file names. "
        "Requires SUPERVISOR or ADMIN role. Idempotent on case_number — returns 409 "
        "if the demo case already exists."
    ),
)
async def generate_demo_case(
    body: DemoGenerateRequest,
    request: Request,
    current_user: User = Depends(require_min_role("SUPERVISOR")),
    db: AsyncSession = Depends(get_db),
) -> DemoGenerateResponse:
    # ------------------------------------------------------------------ #
    # 1. Guard — check if demo case already exists                        #
    # ------------------------------------------------------------------ #
    case_number = "DEMO-MIDNIGHT-001"
    existing = await db.execute(select(Case).where(Case.case_number == case_number))
    if existing.scalar_one_or_none() is not None:
        if not body.auto_ingest:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"Demo case '{case_number}' already exists. "
                    "Delete it or use a different case number."
                ),
            )
        suffix = 2
        while True:
            candidate = f"DEMO-MIDNIGHT-{suffix:03d}"
            exists = await db.execute(select(Case).where(Case.case_number == candidate))
            if exists.scalar_one_or_none() is None:
                case_number = candidate
                break
            suffix += 1

    # Validate volume parameter
    if body.volume not in ("small", "medium", "large"):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail="volume must be 'small', 'medium', or 'large'.",
        )

    # ------------------------------------------------------------------ #
    # 2. Run generator in thread pool (non-blocking)                      #
    # ------------------------------------------------------------------ #
    loop = asyncio.get_running_loop()
    try:
        result: dict[str, Any] = await loop.run_in_executor(
            None,
            _run_generator_sync,
            body.volume,
            body.seed,
        )
    except ImportError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=(
                f"Could not import generate_synthetic_case module. "
                f"Ensure it is present at {_GENERATOR_SCRIPT}. "
                f"Original error: {exc}"
            ),
        )
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Synthetic data generation failed: {exc}",
        )

    output_paths: dict[str, str]  = result["output_paths"]
    record_counts: dict[str, int] = result["record_counts"]

    # ------------------------------------------------------------------ #
    # 3. Create case in DB                                                #
    # ------------------------------------------------------------------ #
    new_case = Case(
        case_number=case_number,
        title="Operation Midnight (Synthetic Demo)",
        description=(
            "Auto-generated synthetic forensic demo case. "
            "Contains planted Operation Midnight scenario: IMEI SIM swap, "
            "accomplice tower co-location, CDR→IPDR burst correlation. "
            "Volume: {volume}. Seed: {seed}.".format(
                volume=body.volume, seed=body.seed
            )
        ),
        status="OPEN",
        created_by=current_user.user_id,
    )
    db.add(new_case)
    await db.flush()  # populate case_id

    # Auto-add creator as LEAD
    membership = CaseMember(
        case_id=new_case.case_id,
        user_id=current_user.user_id,
        case_role="LEAD",
    )
    db.add(membership)
    await db.flush()

    if body.auto_ingest:
        ingest_targets = [
            ("CDR", output_paths.get("format_a_jio_cdr")),
            ("IPDR", output_paths.get("format_a_jio_ipdr")),
            ("TOWER", output_paths.get("format_a_jio_tower")),
        ]
        for dataset_type, raw_path in ingest_targets:
            if not raw_path or not Path(raw_path).is_file():
                continue
            file_path = Path(raw_path)
            content = file_path.read_bytes()
            sha256_hash = hashlib.sha256(content).hexdigest()
            file_type = "xlsx" if content[:4] == b"PK\x03\x04" else "csv"
            header_row_index, delimiter = detect_header_row(content)
            df_raw = _load_dataframe(content, file_type, header_row_index, delimiter)
            if df_raw.is_empty():
                continue
            mappings = map_columns(df_raw.columns, dataset_type)
            file_id = uuid.uuid4()
            df_norm, quality = normalise_dataframe(
                df=df_raw,
                column_mappings=mappings,
                dataset_type=dataset_type,
                file_id=str(file_id),
                timezone_default="Asia/Kolkata",
            )
            ef = await write_to_vault(
                content_bytes=content,
                sha256_hash=sha256_hash,
                original_filename=file_path.name,
                case_id=str(new_case.case_id),
                dataset_type=dataset_type,
                uploaded_by=str(current_user.user_id),
                db=db,
                file_id=file_id,
            )
            write_parquet(
                df=df_norm,
                case_id=str(new_case.case_id),
                dataset_type=dataset_type,
                file_id=str(file_id),
            )
            ef.total_rows = quality["total_rows"]
            ef.valid_rows = quality["valid_rows"]
            ef.duplicate_rows = quality["duplicate_rows"]
            ef.error_rows = quality["error_rows"]
            ef.quality_report_json = quality

        seed_csv = _BACKEND_ROOT / "data" / "cell_site_reference_seed.csv"
        if seed_csv.is_file():
            seed_bytes = seed_csv.read_bytes()
            seed_sha = hashlib.sha256(seed_bytes).hexdigest()
            h_idx, delim = detect_header_row(seed_bytes)
            df_seed = _load_dataframe(seed_bytes, "csv", h_idx, delim)
            seed_rows, _ = normalize_cell_site_rows(df_seed)
            existing_ids_result = await db.execute(
                select(CellSiteReference.cell_id_norm).where(
                    CellSiteReference.cell_id_norm.in_(
                        [row["cell_id_norm"] for row in seed_rows]
                    )
                )
            )
            existing_ids = {row[0] for row in existing_ids_result.all()}
            new_seed_rows = [
                row for row in seed_rows if row["cell_id_norm"] not in existing_ids
            ]
            if new_seed_rows:
                seed_ef = await write_to_vault(
                    content_bytes=seed_bytes,
                    sha256_hash=seed_sha,
                    original_filename=seed_csv.name,
                    case_id=str(new_case.case_id),
                    dataset_type="CELL_SITE",
                    uploaded_by=str(current_user.user_id),
                    db=db,
                )
                for row in new_seed_rows:
                    row["source_evidence_file_id"] = seed_ef.file_id
                    if row["source_provenance"] is None:
                        row["source_provenance"] = f"UPLOAD_SHA256:{seed_sha}"
                    db.add(
                        CellSiteReference(
                            **{
                                key: value
                                for key, value in row.items()
                                if key != "_provided_fields"
                            }
                        )
                    )
        await db.flush()

    # ------------------------------------------------------------------ #
    # 4. Audit log                                                        #
    # ------------------------------------------------------------------ #
    client_ip = (
        request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        or (request.client.host if request.client else None)
    )
    await log_event(
        db=db,
        action_type="DEMO_GENERATED",
        outcome="SUCCESS",
        actor_id=current_user.user_id,
        actor_username=current_user.username,
        actor_role=current_user.role,
        client_ip=client_ip,
        target_resource=f"/api/v1/cases/{new_case.case_id}",
        context={
            "case_number": case_number,
            "volume": body.volume,
            "seed": body.seed,
            "files_generated": list(output_paths.keys()),
        },
    )

    return DemoGenerateResponse(
        case_id=str(new_case.case_id),
        case_number=new_case.case_number,
        title=new_case.title,
        output_files={
            key: Path(path).name
            for key, path in output_paths.items()
        },
        record_counts=record_counts,
    )
