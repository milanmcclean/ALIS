"""One upload, sheet by sheet: extract, OCR when needed, embed, index, report.

Results surface as they exist. Text-layer sheets are read in parallel and are searchable within
seconds. OCR for blind sheets follows. Every finished sheet updates the job's progress, so the UI
and any query in the session see it immediately.

Never-fabricate holds here as everywhere: a value comes only from the shared extractors, a sheet
that can't be read is reported as unread, and a DWG is stored but not guessed at. DXF geometry is
computed from real entities in app/uploads/dxf.py, and nothing interprets what it means.
"""
from __future__ import annotations

import os
import tempfile
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, as_completed, wait
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import datetime, timezone
from multiprocessing import get_context
from pathlib import Path
from typing import Callable, Optional

from app.agents.core.base import probe_vllm
from app.orchestrator.admission import AdmissionTimeout, admission_for
from app.obs import get_logger
from app.parser import sheet_layout
from app.parser.extract import (_VISION_MAX_ZOOM, _VISION_TARGET_LONG_EDGE_PX, _extract_callouts, _extract_spaces,
                                _extract_title_block, _infer_type, _sheet_number_from_stem, apply_layout, cap_for_set,
                                sheet_flag)
from app.parser.vision import BlindPage, make_vision_fallback
from schemas.common import ExtractionMethod
from schemas.document import ExtractionSummary, DocumentSet, Sheet, SheetFlag, SheetType
from training.rag.ingestion import chunk_document, embed_chunks

from . import dxf, extract_worker, sessions
from .policy import extract_workers, session_collection, settings
from .retrieval import session_embed_fn, session_store

_log = get_logger(__name__)
_EMBED_BATCH = 64  # one embedding request at a time; a large DXF layout runs to thousands of chunks

# What "flagged" counts, said once, for the result and anything that shows it.
FLAGGED_MEANING = ("\"Flagged\" counts sheets where the read was limited: a sheet that couldn't be read, or one whose text "
                   "was read but gave no title block, room area or labelled measure to list. It is not a problem found in "
                   "the document. Each flagged sheet carries its reason.")


def heavy_model_resident(cfg: dict) -> bool:
    """The vLLM-versus-ingest guard. The heavy model and OCR together exceed the shared memory pool.
    True means something answers on the heavy endpoint, even if it isn't ready yet. Unreachable means
    no heavy model is running, which is the normal state."""
    endpoint = settings(cfg).get("vllm_guard_endpoint")
    if not endpoint:
        return False
    # A refused connection is the normal unloaded state and must not make OCR wait.
    # A serving, starting, or explicitly busy endpoint can still contend for memory.
    return probe_vllm(endpoint).blocks_ocr


class UploadCancelled(Exception):
    """The upload was discarded while running."""


class UploadPipeline:
    def __init__(self, cfg: dict, job, *, on_progress: Callable[[], None], store=None, embed_fn=None,
                 vision=None, resident_fn: Optional[Callable[[dict], bool]] = None, sleep: Callable = time.sleep):
        p = job.input.parameters
        self.cfg, self.job = cfg, job
        self.session_id, self.upload_id = p["session_id"], p["upload_id"]
        self.filename, self.kind, self.sha256 = p["filename"], p["kind"], p.get("sha256")
        self.path = Path(job.input.files[0])
        self.limits = settings(cfg)
        self.on_progress = on_progress
        self.store = store or session_store(cfg, self.session_id)
        self.embed_fn = embed_fn or session_embed_fn(cfg)
        self.vision = vision or make_vision_fallback(cfg)
        self.resident_fn = resident_fn or heavy_model_resident
        self.sleep = sleep
        self.t0 = time.time()
        self.sheets: dict[int, dict] = {}
        self.models: dict[int, Sheet] = {}
        self.layouts: dict[int, dict] = {}
        self._kept: dict = {}  # labelled measures and room areas kept so far, against the bounds for one file
        self.summary = ExtractionSummary()
        self.dxf_review: list = []
        self._lock = threading.Lock()
        job.progress = {"stage": "starting", "session_id": self.session_id, "upload_id": self.upload_id,
                        "filename": self.filename, "collection": session_collection(cfg, self.session_id),
                        "sheets_total": None, "sheets_done": 0, "sheets_indexed": 0, "chunks": 0,
                        "first_sheet_seconds": None, "sheets": []}

    # ---- progress ----------------------------------------------------------------------------
    def _publish(self, stage: Optional[str] = None) -> None:
        with self._lock:
            pr = self.job.progress
            if stage:
                pr["stage"] = stage
            pr["sheets"] = [self.sheets[k] for k in sorted(self.sheets)]
            pr["sheets_done"] = len(self.sheets)
            pr["sheets_indexed"] = sum(1 for s in self.sheets.values() if s["state"] == "indexed")
            pr["chunks"] = sum(s["chunks"] for s in self.sheets.values())
            self.job.updated_at = datetime.now(timezone.utc)
            self.on_progress()
        sessions.update_upload(self.cfg, self.session_id, self.upload_id, state="running",
                               sheets_total=pr["sheets_total"], sheets_indexed=pr["sheets_indexed"])

    def _check_cancelled(self) -> None:
        if not self.path.exists():
            raise UploadCancelled()

    # ---- one sheet -----------------------------------------------------------------------------
    def _read_sheet(self, text: str, page_no: int, method: ExtractionMethod, conf_scale: float,
                    more_spaces: Optional[list] = None, more_callouts: Optional[list] = None,
                    layout: Optional[dict] = None) -> Sheet:
        """The shared never-fabricate extractors, over a text layer or recovered OCR text. Values read
        some other way, from DXF geometry, join theirs. They never pass through the text patterns.
        `layout` is a text-layer page's reading by position: its title block and its labelled measures."""
        self._label_limits: list = []
        tb, found = _extract_title_block(text, page_no, method=method, conf_scale=conf_scale, limits=self._label_limits)
        found = apply_layout(tb, layout, page_no) or found
        number = tb.sheet_number.value if tb.sheet_number else None
        if number is None and self.job.progress["sheets_total"] == 1:
            number = _sheet_number_from_stem(Path(self.filename).stem)
        label = number or f"p{page_no}"
        spaces = _extract_spaces(text, label, page_no, method=method, conf_scale=conf_scale, limits=self._label_limits)
        callouts = _extract_callouts(text, None, label, page_no, method=method, conf_scale=conf_scale,
                                     measures=layout["measures"] if layout else None, limits=self._label_limits)
        nothing_read = not found and not spaces and not callouts and not more_spaces and not more_callouts
        # What the text patterns read is held to the bounds for one file; a bound that is reached goes into the
        # sheet's `limitations`. Values from DXF geometry are bounded where they are read (dxf_max_items).
        cap_for_set(spaces, callouts, self._kept, self._label_limits)
        spaces += more_spaces or []
        callouts += more_callouts or []
        flags = []
        if nothing_read:
            self.summary.values_flagged_unverified += 1
            flags.append(sheet_flag(layout["paths"] >= sheet_layout.MIN_DRAWING_PATHS if layout else None))
        return Sheet(sheet_number=label, sheet_type=_infer_type(number), title_block=tb, spaces=spaces,
                     callouts=callouts, raw_text=None, page=page_no, flags=flags)

    def _flag(self, page_no: int, code: str, message: str) -> None:
        """Record why a sheet is flagged, on its row and on its saved sheet. The count is kept by the caller."""
        flag = SheetFlag(code=code, message=message)
        if page_no in self.models:
            self.models[page_no].flags.append(flag)
        if page_no in self.sheets:
            self.sheets[page_no].setdefault("flags", []).append(flag.model_dump())

    def _index(self, page_no: int, text: str, *, method: ExtractionMethod, conf_scale: float, content: str,
               sheet_label: Optional[str] = None, dxf_layout: Optional[dict] = None,
               layout: Optional[dict] = None) -> None:
        """Read, chunk, embed, and write one sheet to the session collection."""
        self._check_cancelled()
        more_spaces, more_callouts = (dxf.structured_values(dxf_layout, sheet_label, page_no, self.filename)
                                      if dxf_layout else ([], []))
        sheet = self._read_sheet(text, page_no, method, conf_scale, more_spaces, more_callouts, layout)
        if layout:
            self.layouts[page_no] = layout
        if content == "ocr":
            # A sheet with no text layer has its text nowhere but here. Kept on the sheet so save_document_set can
            # put it in the side map Plan Review reads; without it a scanned plan is reviewed against no text at
            # all. Text-layer sheets are re-read from the file, so theirs is not duplicated.
            sheet.raw_text = text
        if sheet_label:
            sheet.sheet_number = sheet_label
        self.models[page_no] = sheet
        title = sheet.title_block.sheet_title.value if sheet.title_block.sheet_title else None
        # `identified` is False when sheet_number is only the page placeholder ("p4"): the page reference is kept,
        # and nothing is claimed about the sheet's own number.
        row = {"page": page_no, "sheet_number": sheet.sheet_number, "sheet_title": title,
               "sheet_type": sheet.sheet_type.value, "method": content, "chars": len(text.strip()),
               "chunks": 0, "spaces": len(sheet.spaces), "callouts": len(sheet.callouts),
               "state": "indexed", "note": None,
               # "drawing" or "text" from how much linework the page carries; "unknown" where that wasn't measured.
               "page_kind": ("unknown" if not layout else "drawing" if layout["paths"] >= sheet_layout.MIN_DRAWING_PATHS else "text"),
               "identified": bool(sheet_label or sheet.title_block.sheet_number is not None
                                  or sheet.sheet_number != f"p{page_no}"),
               "flags": [f.model_dump() for f in sheet.flags],
               # What the layout reading left unread on this sheet, and why (see sheet_layout's bounds). Usually empty.
               "limitations": list((layout or {}).get("limits") or []) + list(getattr(self, "_label_limits", []))}
        where = {"source": f"{self.upload_id}/{self.filename}#p{page_no}", "doc_type": f"upload_{self.kind}",
                 "ingest_run": f"upload-{self.upload_id}"}
        provenance = {"source_scope": "session", "session_id": self.session_id, "upload_id": self.upload_id,
                      "source_filename": self.filename, "source_relpath": self.filename,
                      "source_page": page_no, "source_sheet": sheet.sheet_number, "content_kind": content,
                      "file_sha256": self.sha256}
        if dxf_layout:
            row["geometry"] = dxf.compact_summary(dxf_layout)
            if not text.strip():
                row["note"] = f"layout {sheet.sheet_number} has no text entities, so only its geometry was indexed"
        try:
            chunks = (dxf.layout_chunks(dxf_layout, provenance=provenance, **where) if dxf_layout
                      else chunk_document(text, extra_provenance=provenance, **where))
            row["chunks"] = sum(self.store.upsert(embed_chunks(chunks[i:i + _EMBED_BATCH], self.embed_fn))
                                for i in range(0, len(chunks), _EMBED_BATCH))
            if not chunks:
                row.update(state="unread", note="no text on this sheet")
                self.summary.values_flagged_unverified += 1
                flagged = ("no_text", "No text could be taken from this sheet, so it isn't searchable and nothing on it was listed.")
            else:
                flagged = None
        except Exception as e:  # noqa: BLE001 — one sheet can't sink the set; it is reported, not hidden
            _log.error("upload %s page %d not indexed: %r", self.upload_id, page_no, e)
            row.update(state="failed", note="could not be indexed")
            self.summary.values_flagged_unverified += 1
            flagged = ("not_read", "This sheet was read but could not be indexed, so it isn't searchable.")
        self.summary.sheets_parsed += 1
        self.sheets[page_no] = row
        if flagged:
            self._flag(page_no, *flagged)
        if self.job.progress["first_sheet_seconds"] is None and row["state"] == "indexed":
            self.job.progress["first_sheet_seconds"] = round(time.time() - self.t0, 2)
        self._publish()

    def _mark_unread(self, page_no: int, state: str, note: str) -> None:
        flag = SheetFlag(code="not_read", message=f"This sheet was not read: {note.rstrip('.')}. Nothing on it was "
                                                  "extracted, and it isn't searchable.")
        self.models[page_no] = Sheet(sheet_number=f"p{page_no}", sheet_type=SheetType.other, page=page_no, flags=[flag])
        self.summary.sheets_parsed += 1
        self.summary.values_flagged_unverified += 1
        self.sheets[page_no] = {"page": page_no, "sheet_number": f"p{page_no}", "sheet_title": None,
                                "sheet_type": "other", "method": "none", "chars": 0, "chunks": 0, "spaces": 0,
                                "callouts": 0, "state": state, "note": note, "identified": False,
                                "flags": [flag.model_dump()]}
        self._publish()

    # ---- the guard -----------------------------------------------------------------------------
    def _wait_for_gpu(self) -> bool:
        """Hold OCR while the heavy model is resident. False means it never cleared in time."""
        deadline = time.time() + float(self.limits["vllm_guard_wait_s"])
        waited = False
        while self.resident_fn(self.cfg):
            self._check_cancelled()
            if time.time() >= deadline:
                return False
            if not waited:
                waited = True
                self._publish("waiting_for_gpu")
            self.sleep(float(self.limits["vllm_guard_poll_s"]))
        if waited:
            self._publish("ocr")
        return True

    # ---- whole files ---------------------------------------------------------------------------
    def _pool(self, n: int) -> ProcessPoolExecutor:
        return ProcessPoolExecutor(max_workers=max(1, n), mp_context=get_context("spawn"))

    @staticmethod
    def _stop_workers(pool: ProcessPoolExecutor) -> None:
        """End a pool's processes now. Shutting a pool down waits for what's running, and the ingest lane
        has one consumer, so one worker stuck in a parser would otherwise hold up every later upload."""
        for worker in list((pool._processes or {}).values()):
            worker.kill()
        pool.shutdown(wait=False, cancel_futures=True)

    def _run_pages(self) -> None:
        path = str(self.path)
        include_vector = bool(self.cfg.get("vision_blind_include_vector", True))
        vector_min = int(self.cfg.get("vision_blind_vector_min_paths", 50))
        long_edge = int(self.cfg.get("vision_render_long_edge_px", _VISION_TARGET_LONG_EDGE_PX))
        max_zoom = float(self.cfg.get("vision_render_max_zoom", _VISION_MAX_ZOOM))
        workers = extract_workers(self.cfg)
        stall = float(self.limits["extract_stall_timeout_s"])
        recheck = float(self.limits["text_recheck_timeout_s"])
        probe = self._pool(1)
        try:
            total = probe.submit(extract_worker.page_count, path).result(timeout=stall)
        except FutureTimeout:
            self._stop_workers(probe)
            raise ValueError("opening the file took too long, so it was stopped") from None
        except Exception as e:  # noqa: BLE001 — damaged or locked: say so instead of failing blankly
            raise ValueError("the file couldn't be opened. It may be damaged or password protected") from e
        finally:
            probe.shutdown(wait=False, cancel_futures=True)
        if total > int(self.limits["max_pages"]):
            raise ValueError(f"{total} pages is over the {self.limits['max_pages']} page limit")
        self.job.progress["sheets_total"] = total
        self.job.progress["extract_workers"] = min(workers, total)
        self._publish("extracting")

        blind = []
        pool = self._pool(min(workers, total))
        try:
            futures = {pool.submit(extract_worker.extract_page, path, i, force_blind=self.kind == "image",
                                   include_vector=include_vector, vector_min_paths=vector_min,
                                   recheck_timeout_s=recheck): i + 1
                       for i in range(total)}
            pending, last_finished = set(futures), time.monotonic()
            while pending:
                # A short wait, so a discarded upload stops its workers within seconds.
                done, pending = wait(pending, timeout=min(2.0, stall), return_when=FIRST_COMPLETED)
                self._check_cancelled()
                if done:
                    last_finished = time.monotonic()
                elif time.monotonic() - last_finished >= stall:
                    _log.error("upload %s: no sheet finished in %.0fs, stopping %d", self.upload_id, stall, len(pending))
                    self._stop_workers(pool)
                    for fut in pending:
                        self._mark_unread(futures[fut], "failed", "reading this sheet took too long, so it was stopped")
                    pending = set()
                    pool = self._pool(1)  # OCR still renders what was read
                for fut in done:
                    try:
                        page = fut.result()
                    except Exception as e:  # noqa: BLE001 — one damaged page can't sink the set
                        _log.error("upload %s page %d not read: %r", self.upload_id, futures[fut], e)
                        self._mark_unread(futures[fut], "failed", "this sheet could not be read")
                        continue
                    if page["blind"]:
                        blind.append(page)
                    elif page["text"].strip():
                        self._index(page["page"], page["text"], method=ExtractionMethod.vector, conf_scale=1.0,
                                    content="vector", layout=page.get("layout"))
                    else:
                        self._mark_unread(page["page"], "unread", "blank sheet: no text and no visual content")

            if not blind:
                return
            self.summary.sheets_via_vision = len(blind)
            blind.sort(key=lambda b: b["page"])
            self._publish("ocr")
            with tempfile.TemporaryDirectory(prefix="upload-render-", dir=self.path.parent) as tmp, \
                    ThreadPoolExecutor(max_workers=max(1, int(self.limits["ocr_workers"]))) as ocr:
                def read_one(b):
                    # Checked per sheet: the heavy model can start partway through a long set.
                    if not self._wait_for_gpu():
                        return b, "deferred"
                    out = os.path.join(tmp, f"p{b['page']}.png")
                    try:
                        with admission_for(self.cfg).lease(float(self.limits.get("vllm_guard_wait_s", 0))):
                            ok = pool.submit(extract_worker.render_page, path, b["page"] - 1, long_edge, max_zoom, out).result(timeout=stall)
                            if not ok:
                                return b, None
                            with open(out, "rb") as f:
                                png = f.read()
                            os.unlink(out)
                            return b, self.vision.read_blind_page(BlindPage(
                                page_number=b["page"], image_png=png, width=b["width"], height=b["height"], reason=b["reason"]))
                    except AdmissionTimeout:
                        return b, "deferred"
                    except UploadCancelled:
                        raise
                    except FutureTimeout:
                        _log.error("upload %s page %d: rendering took too long", self.upload_id, b["page"])
                        self._stop_workers(pool)
                        return b, None
                    except Exception as e:  # noqa: BLE001 — reported as unread below
                        _log.error("upload %s page %d not read by OCR: %r", self.upload_id, b["page"], e)
                        return b, None
                for fut in as_completed([ocr.submit(read_one, b) for b in blind]):
                    b, res = fut.result()
                    self._check_cancelled()
                    if res == "deferred":
                        self._mark_unread(b["page"], "deferred",
                                          "not read: the heavy model stayed resident, and OCR can't share the GPU with it")
                        continue
                    text = getattr(res, "ocr_text", "") or "" if res else ""
                    if res and res.resolved and text.strip():
                        self._index(b["page"], text, method=ExtractionMethod.vision, conf_scale=0.8, content="ocr")
                    else:
                        note = (res.note if res else "") or "OCR could not read this sheet"
                        self._mark_unread(b["page"], "unread", note)
        except UploadCancelled:
            self._stop_workers(pool)  # don't sit through what's running or queued
            raise
        finally:
            pool.shutdown()

    def _run_dxf(self) -> None:
        # ezdxf loads the whole file, so its size is what bounds the worker's memory.
        limit = int(self.limits["dxf_max_bytes"])
        if self.path.stat().st_size > limit:
            raise ValueError(f"DXF files over {limit // 1024 ** 2} MB can't be read yet")
        pool = self._pool(1)
        try:
            layouts = pool.submit(extract_worker.read_dxf, str(self.path), int(self.limits["dxf_max_items"])).result(
                timeout=float(self.limits["dxf_read_timeout_s"]))
        except FutureTimeout:
            self._stop_workers(pool)  # a hung parse must not stall the ingest lane
            raise ValueError("reading the DXF took too long, so it was stopped") from None
        except Exception as e:  # noqa: BLE001
            raise ValueError("the DXF couldn't be opened. It may be damaged") from e
        finally:
            pool.shutdown(wait=False, cancel_futures=True)
        self.job.progress["sheets_total"] = len(layouts)
        self._publish("extracting")
        for n, layout in enumerate(layouts, start=1):
            if layout["entity_total"]:
                # Geometry is `vector` provenance. Plain text keeps its own label, as it always has.
                self._index(n, layout["text"], method=ExtractionMethod.vector, conf_scale=1.0,
                            content="dxf_text" if layout["text"].strip() else "vector",
                            sheet_label=layout["layout"], dxf_layout=layout)
            else:
                note = f"layout {layout['layout']} has no entities"
                if layout["recovered"]:
                    note += ", and the file was damaged"
                self._mark_unread(n, "unread", note)
                self.models[n].sheet_number = layout["layout"]
                self.sheets[n].update(sheet_number=layout["layout"], geometry=dxf.compact_summary(layout))
            reasons = dxf.review_reasons(layout)
            if reasons:
                self.summary.values_flagged_unverified += 1
                self.dxf_review.extend(f"{layout['layout']}: {r}" for r in reasons)
                self._flag(n, "dxf_review", "To check on this layout: " + "; ".join(reasons) + ".")

    def run(self) -> dict:
        self.store_ready()
        if self.kind == "dwg":
            self.job.progress["sheets_total"] = 1
            self._mark_unread(1, "unread", "stored but not read: DWG needs converting to DXF or PDF first")
        elif self.kind == "dxf":
            self._run_dxf()
        else:
            self._run_pages()
        return self._finish()

    def store_ready(self) -> None:
        ensure = getattr(self.store, "ensure_collection", None)
        if ensure:
            ensure()

    # ---- wrap-up -------------------------------------------------------------------------------
    def _settle_titles(self) -> None:
        """With every sheet read, settle sheet titles across the set: title-block lettering that most sheets repeat
        (the project's name, its address) is nobody's sheet title, and what differs beside the number is."""
        constants = sheet_layout.set_constants([l.get("title_candidates") or [] for l in self.layouts.values()])
        if not constants:
            return
        for page_no, layout in self.layouts.items():
            sheet, row = self.models.get(page_no), self.sheets.get(page_no)
            if sheet is None or row is None:
                continue
            if apply_layout(sheet.title_block, layout, page_no, constants):
                row["sheet_title"] = sheet.title_block.sheet_title.value if sheet.title_block.sheet_title else None

    def _flagged(self, rows: list) -> dict:
        """The flagged count, explained: what it means, how many sheets for each reason, and each sheet's reason."""
        sheets = [{"page": r["page"], "sheet_number": r["sheet_number"], "code": f["code"], "message": f["message"]}
                  for r in rows for f in r.get("flags") or []]
        by_reason: dict = {}
        for s in sheets:
            by_reason[s["code"]] = by_reason.get(s["code"], 0) + 1
        return {"count": self.summary.values_flagged_unverified, "meaning": FLAGGED_MEANING, "by_reason": by_reason,
                "sheets": sheets}

    def _finish(self) -> dict:
        self._settle_titles()
        rows = [self.sheets[k] for k in sorted(self.sheets)]
        total, indexed = len(rows), sum(1 for r in rows if r["state"] == "indexed")
        unread = [r for r in rows if r["state"] != "indexed"]
        document_set = DocumentSet(
            project_id=self.upload_id, sheets=[self.models[k] for k in sorted(self.models)],
            sheet_index={r["sheet_number"]: r["sheet_title"] or r["sheet_type"] for r in rows},
            extraction_timestamp=datetime.now(), extraction_summary=self.summary)
        # Before the upload reads as complete, so "nothing pending" always means the set is there to load.
        try:
            sessions.save_document_set(self.cfg, self.session_id, self.upload_id, document_set,
                                       [{"sheet": r["sheet_number"], "note": r["note"]} for r in unread])
        except Exception as e:  # noqa: BLE001 — search still works; a checklist run reports the set as unavailable
            _log.error("upload %s document set not saved: %r", self.upload_id, e)
        text = (f"Read {indexed} of {total} sheet{'s' if total != 1 else ''} from {self.filename}. "
                f"You can ask about {'it' if indexed else 'it once sheets are readable'} in this conversation.")
        if unread:
            pages = ", ".join(str(r["page"]) for r in unread[:12]) + ("…" if len(unread) > 12 else "")
            text += f" Not read: sheet position{'s' if len(unread) > 1 else ''} {pages}. {unread[0]["note"].rstrip(".")}."
        geometry = [r["geometry"] for r in rows if r.get("geometry")]
        if geometry:
            text += (f" From the DXF's entities: {sum(g['dimensions'] for g in geometry)} dimensions, "
                     f"{sum(g['inserts'] for g in geometry)} block inserts, "
                     f"{sum(g['closed_polylines'] for g in geometry)} closed polylines. "
                     "Nothing says what the geometry represents.")
        if self.dxf_review:
            shown = "; ".join(self.dxf_review[:4]) + ("; and more" if len(self.dxf_review) > 4 else "")
            text += f" To check: {shown}."
        # Kept in progress too: results live in memory, and progress survives a restart.
        self.job.progress.update(finished_seconds=round(time.time() - self.t0, 2), summary=text)
        self._publish("complete")
        sessions.update_upload(self.cfg, self.session_id, self.upload_id, state="complete", sheets_total=total,
                               sheets_indexed=indexed)
        out = {"summary": text, "session_id": self.session_id, "upload_id": self.upload_id,
               "filename": self.filename, "sha256": self.sha256, "collection": self.job.progress["collection"],
               "sheets": rows, "document_set": document_set.model_dump(mode="json"),
               "flagged": self._flagged(rows)}
        if geometry:
            out["geometry"] = geometry
        return out
