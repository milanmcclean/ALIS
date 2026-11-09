"""Phase-3 milestone: build, validate, and export the platform schemas.

Constructs one realistic example of every top-level model with full provenance on every
value, validates them (Pydantic raises on malformed data), and exports each model's JSON
Schema to schemas/json/. Prints PASS/FAIL for: imports, example validation, schema export.

Run with: ALIS_CONFIG=local .venv/bin/python scripts/validate_schemas.py
"""
import json
import sys
from datetime import date, datetime
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

results = {"all models import": False, "all examples validate": False, "json schema exported": False}

# ---- 1. imports ----
try:
    from config.loader import load_config  # noqa: E402
    from schemas.common import (  # noqa: E402
        ExtractionMethod, ModelTier, Provenance, ProvenancedValue, VerificationState,
    )
    from schemas.jobs import (  # noqa: E402
        ApplicationType, Job, JobInput, JobStatus,
    )
    from schemas.document import (  # noqa: E402
        BoundingBox, Callout, CalloutKind, ExtractionSummary, DocumentSet, Sheet, SheetType,
        Space, TitleBlock,
    )
    from schemas.checklist import (  # noqa: E402
        ChecklistItem, ComplianceReport, ComplianceResultItem, ItemStatus,
        Checklist, RequirementCategory,
    )
    from schemas.markup import Annotation, AnnotationType, MarkupSet  # noqa: E402
    from schemas.rendering import RefinementType, RenderJob  # noqa: E402
    results["all models import"] = True
except Exception as e:  # noqa: BLE001
    print(f"IMPORT FAILED: {e}")
    for k, v in results.items():
        print(f"  [{'PASS' if v else 'FAIL'}] {k}")
    sys.exit(1)

T0 = datetime(2026, 6, 28, 9, 0, 0)


def pv(value, method=ExtractionMethod.vector, conf=0.95, sheet="A-001", page=1, note=None,
       verification=VerificationState.unverified):
    """Build a ProvenancedValue with a populated Provenance."""
    return ProvenancedValue(
        value=value,
        provenance=Provenance(
            source_sheet=sheet, source_page=page, method=method,
            confidence=conf, verification=verification, note=note,
        ),
    )


def build_examples():
    # --- Job (envelope; here, a document-read task routed to the vision tier) ---
    job = Job(
        job_id="job-0001",
        application=ApplicationType.document_read,
        status=JobStatus.queued,
        model_tier=ModelTier.vision,
        input=JobInput(
            files=["data/incoming/sample_project_setA.pdf"],
            parameters={"set_name": "Sample Project - Set A"},
            instruction=None,
        ),
        created_at=T0,
        updated_at=T0,
        requires_human_review=True,
        provenance_summary="24 sheets parsed (3 via vision); 5 values unverified.",
        log=["queued", "assigned tier=vision"],
    )

    # --- DocumentSet (shared document understanding) ---
    title_block = TitleBlock(
        project_name=pv("Sample Project"),
        project_address=pv("100 Example Lane, Sampletown"),
        parcel_apn=pv("000-000-000"),
        sheet_number=pv("A-001"),
        sheet_title=pv("Cover Sheet & Project Data"),
        document_date=pv("2026-05-12"),
        revision_id=pv("Rev 2"),
        stamp_present=pv(True, method=ExtractionMethod.vision, conf=0.88),
        designer_org=pv("ALIS"),
    )
    sheet_cover = Sheet(
        sheet_number="A-001",
        sheet_type=SheetType.title,
        title_block=title_block,
        callouts=[
            Callout(kind=CalloutKind.square_footage,
                    value=pv("2,450 SF conditioned", conf=0.92),
                    location_on_sheet=BoundingBox(x=410.0, y=120.0, width=180.0, height=40.0, page=1)),
            Callout(kind=CalloutKind.lot_coverage, value=pv("38%", conf=0.81)),
        ],
        raw_text="PROJECT DATA ... CONDITIONED AREA 2,450 SF ... LOT COVERAGE 38% ...",
    )
    sheet_floor = Sheet(
        sheet_number="A-201",
        sheet_type=SheetType.building,
        title_block=TitleBlock(sheet_number=pv("A-201", sheet="A-201"),
                               sheet_title=pv("Area Schedule", sheet="A-201")),
        spaces=[
            Space(name=pv("Living Room", sheet="A-201"),
                  area_sqft=pv(320.0, sheet="A-201", conf=0.9),
                  dimensions=pv("16'-0\" x 20'-0\"", sheet="A-201")),
            Space(name=pv("Primary Bedroom", sheet="A-201"),
                  area_sqft=pv(240.0, sheet="A-201", conf=0.87),
                  occupancy_classification=pv("R-3", sheet="A-201",
                                              method=ExtractionMethod.vision, conf=0.7)),
        ],
        callouts=[
            Callout(kind=CalloutKind.egress,
                    value=pv("Egress window at Primary Bedroom, 5.7 SF clear",
                             sheet="A-201", method=ExtractionMethod.vision, conf=0.74),
                    location_on_sheet=BoundingBox(x=88.0, y=540.0, width=60.0, height=30.0, page=1)),
        ],
    )
    document_set = DocumentSet(
        project_id="sample-project-2026",
        sheets=[sheet_cover, sheet_floor],
        sheet_index={"A-001": "Cover Sheet & Project Data", "A-201": "Area Schedule"},
        extraction_timestamp=T0,
        extraction_summary=ExtractionSummary(sheets_parsed=2, sheets_via_vision=1,
                                             values_flagged_unverified=3),
    )

    # --- Checklist (knowledge-base seed) ---
    checklist = Checklist(
        authority_name="Example City",
        authority_id="sb-city-ca",
        checklist_type="example_review",
        version="2026.1",
        effective_date=date(2026, 1, 1),
        items=[
            ChecklistItem(requirement_id="SB-A1", description="Site data with setbacks",
                          category=RequirementCategory.sheet_required,
                          satisfied_by_sheet_types=[SheetType.building, SheetType.civil],
                          mandatory=True, reference="SBMC 28.15"),
            ChecklistItem(requirement_id="SB-D1", description="Conditioned floor area",
                          category=RequirementCategory.data_required,
                          satisfied_by_sheet_types=[SheetType.title], mandatory=True),
            ChecklistItem(requirement_id="SB-C1", description="Energy calculations",
                          category=RequirementCategory.calculation_required,
                          satisfied_by_sheet_types=[SheetType.other], mandatory=True),
        ],
    )

    # --- ComplianceReport (checklist result over the DocumentSet) ---
    report = ComplianceReport(
        project_id="sample-project-2026",
        authority_id="sb-city-ca",
        items=[
            ComplianceResultItem(requirement_id="SB-D1", status=ItemStatus.satisfied,
                                 satisfied_by=[pv("2,450 SF conditioned", conf=0.92)],
                                 confidence=0.92,
                                 verification=VerificationState.unverified),
            ComplianceResultItem(requirement_id="SB-A1", status=ItemStatus.needs_review,
                                 satisfied_by=[pv("Setbacks shown on A-101",
                                                  method=ExtractionMethod.vision, conf=0.6,
                                                  sheet="A-101")],
                                 confidence=0.6,
                                 reviewer_note="Front setback dimension partially obscured.",
                                 verification=VerificationState.flagged),
            ComplianceResultItem(requirement_id="SB-C1", status=ItemStatus.missing,
                                 satisfied_by=[], confidence=0.99,
                                 reviewer_note="No energy calculation sheet found in set."),
        ],
        summary={"satisfied": 1, "needs_review": 1, "missing": 1, "not_applicable": 0},
        generated_at=T0,
        requires_human_review=True,
    )

    # --- MarkupSet (markup application) ---
    markup = MarkupSet(
        project_id="sample-project-2026",
        source_document_ref="documentset://sample-project-2026",
        annotations=[
            Annotation(annotation_id="ann-1", sheet_number="A-101",
                       location=BoundingBox(x=120.0, y=300.0, width=90.0, height=24.0, page=1),
                       type=AnnotationType.flag, text="Confirm front setback dimension.",
                       author="system:checklist_check",
                       provenance=Provenance(source_sheet="A-101", source_page=1,
                                             method=ExtractionMethod.generated, confidence=0.6,
                                             verification=VerificationState.unverified)),
            Annotation(annotation_id="ann-2", sheet_number="A-201",
                       location=BoundingBox(x=88.0, y=540.0, width=60.0, height=30.0, page=1),
                       type=AnnotationType.note, text="Egress verified at review.",
                       author="human:reviewer",
                       provenance=Provenance(method=ExtractionMethod.manual, confidence=1.0,
                                             verification=VerificationState.human_confirmed)),
        ],
        output_ref=None,
        created_at=T0,
    )

    # --- RenderJob (rendering-refinement application) ---
    render = RenderJob(
        job_id="render-0001",
        source_image_ref="data/incoming/renders/street_view_raw.png",
        instruction="Make photoreal at golden hour; warm relight; keep geometry.",
        refinement_type=RefinementType.photoreal,
        workflow_ref="comfyui://workflows/photoreal_relight_v1.json",
        output_image_ref=None,
        provenance=Provenance(method=ExtractionMethod.generated, confidence=0.9,
                              verification=VerificationState.unverified,
                              note="image-to-image refinement"),
        created_at=T0,
    )

    return {
        "Job": job, "DocumentSet": document_set, "Checklist": checklist,
        "ComplianceReport": report, "MarkupSet": markup, "RenderJob": render,
    }


def main():
    try:
        cfg = load_config()
        print(f"Environment: {cfg['_environment']}")
    except Exception as e:  # noqa: BLE001
        print(f"(config load note: {e})")

    # ---- 2. build + validate examples ----
    try:
        examples = build_examples()
        for name, model in examples.items():
            # round-trip through JSON to fully exercise validation/serialization
            dumped = model.model_dump_json()
            type(model).model_validate_json(dumped)
            print(f"  validated {name}")
        results["all examples validate"] = True
    except Exception as e:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        print(f"EXAMPLE VALIDATION FAILED: {e}")
        examples = {}

    # ---- 3. export JSON Schema ----
    try:
        out_dir = PROJECT_ROOT / "schemas" / "json"
        out_dir.mkdir(parents=True, exist_ok=True)
        top_level = {
            "Job": Job, "DocumentSet": DocumentSet, "Checklist": Checklist,
            "ComplianceReport": ComplianceReport, "MarkupSet": MarkupSet, "RenderJob": RenderJob,
        }
        written = []
        for name, cls in top_level.items():
            path = out_dir / f"{name}.schema.json"
            path.write_text(json.dumps(cls.model_json_schema(), indent=2))
            written.append(path.name)
        print(f"  wrote {len(written)} schemas to schemas/json/: {', '.join(written)}")
        results["json schema exported"] = len(written) == len(top_level)
    except Exception as e:  # noqa: BLE001
        print(f"JSON SCHEMA EXPORT FAILED: {e}")

    print("\n=== validate_schemas summary ===")
    for k, v in results.items():
        print(f"  [{'PASS' if v else 'FAIL'}] {k}")
    sys.exit(0 if all(results.values()) else 1)


if __name__ == "__main__":
    main()
