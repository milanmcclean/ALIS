# Parsing and ingest

How a sheet becomes structured values and searchable text, and how the curated index stays curated. The default field extractors target one example document class, sheets with title blocks. Other classes can add label patterns through `config/extraction_labels.local.yaml`, and the text and OCR paths don't depend on them.

## Parse stack

| Stage | Component | Behavior |
|---|---|---|
| Text layer | PyMuPDF, with a pdfplumber cross-check | Used when a page has at least 15 characters |
| Blind-page detection | `extract.py`, `extract_worker.py` | Low text plus a raster image or at least 50 vector paths routes to vision, so text-as-curves pages aren't dropped |
| OCR | Nemotron-Parse v1.1, `vision.py` | Renders up to 6000 px and reads the whole page, edge strips, and a near-native corner crop, because a downscaled full page loses small text |
| Vision alternative | Qwen3-VL 32B | Selected by `vision_backend: qwen3vl` |
| Field extraction | Label patterns in `extract.py` | Header fields, areas, and callouts over text or OCR. A field is set only on a real match. A deployment can add patterns through `config/extraction_labels.local.yaml` |
| DXF | ezdxf, `app/uploads/dxf.py` | Per layout: stated units, extents, layer and type counts, positioned text, dimensions, block inserts with attributes, closed polyline areas and perimeters, and line, arc, and circle totals by layer. See [DXF](#dxf) |
| DWG | Spooled, reported unread | No converter is installed on the compute node. Convert to DXF or PDF first. The ODA File Converter is the intended step, and it isn't wired in |

## Reading a sheet

The same steps serve `document_read` (`app/parser/extract.py`) and uploads (`app/uploads/`).

1. **Text layer first.** PyMuPDF reads the page, with a pdfplumber cross-check before calling a page empty.
2. **Blind-page detection.** A page under 15 characters of text, with a raster image or at least 50 vector paths, is "blind". The vector check matters: a plotted sheet with text converted to curves has no text and no image, and would otherwise vanish.
3. **OCR for blind pages.** The page renders at up to 6000 pixels on the long edge and goes to the configured `vision_backend`. Nemotron-Parse reads several crops, because a whole-sheet pass loses small title-block text:
   - the whole sheet, downscaled
   - the right and bottom edge strips
   - the bottom-right corner, near native resolution
4. **Shared extractors.** Title block, room areas, and callouts come from labelled patterns, over the text layer or the OCR text alike. A field is set only on a real match. OCR values carry `method=vision` and a lower confidence.

An unreadable page is flagged. No code path writes a placeholder.

## OCR that invents text

Given a page with no text on it, the OCR model can answer with a plausible-looking invention. On pure noise it returned a Chinese table of years. It reports no confidence, so `app/parser/ocr_quality.py` stands in for one, and a page that fails either check is reported as unread rather than indexed:

- **Before the model:** a document has quiet background, and noise or texture has almost none. A page with under 8% quiet blocks (`ocr_min_quiet_share`) isn't sent to the model.
- **After the model:** the model's layout tokens and runaway empty table rows are removed. What's left must hold some text, mostly in the Latin script (`ocr_max_foreign_letters`; set it to 1 for a deployment that reads other scripts), and not be one token repeated.

## File types in an upload

| Type | Handling |
|---|---|
| PDF | As above, sheet by sheet |
| PNG, JPEG, TIFF | Always treated as a blind page and sent to OCR |
| DXF | Entities and measures, one "sheet" per layout. See [DXF](#dxf). A layout with no entities reports as unread |
| DWG | Stored and reported as unread. No converter is installed on the compute node, and nothing there can open it |

A file's first bytes must match its extension, or it's refused.

## DXF

`read_dxf` runs in a worker process, and `app/uploads/dxf.py` does the work. Damaged files go through ezdxf's tolerant loader, and the result says so. A file neither loader can open is reported as unreadable.

**What's read, per layout:**

| Item | What you get |
|---|---|
| Units | `$INSUNITS` as stated, in model space only |
| Extents | Bounds of line ends, polyline vertices, arc and circle outlines, text anchors, block insertion points, and dimension text positions |
| Layers and types | Entity counts per layer and per entity type, including types that aren't otherwise read |
| Text | TEXT, MTEXT, and ATTRIB, with x, y, layer, and height. MTEXT format codes are removed |
| Dimensions | DIMENSION of type linear, aligned, angular, diameter, radius, and ordinate: the measured value, override text, type, layer, and position. DIMLFAC is reported beside the value, not applied |
| Blocks | INSERT name, count per name, position, layer, array copies, and attribute tags and values |
| Closed polylines | LWPOLYLINE and POLYLINE with the closed flag set: area and perimeter, counting bulges. A 3D outline not in one plane has a perimeter and no area |
| Linework | LINE, ARC, and CIRCLE counts and total length, per layer |

**Where it goes:**

- **Chunks.** Text is `content_kind: dxf_text`, each line with its layer and position. Everything else is `dxf_geometry`, one line per item, and every chunk's header carries the layout and units. Geometry chunks also store `value_method: vector` and a note saying the value was computed from geometry, and the citation repeats both.
- **Structured values.** A dimension becomes a `Callout` of kind `dimension`. A closed polyline with an area becomes a `Space` named "Closed polyline on layer X". These are `method=vector`, `unverified`, with a note saying they were computed from geometry. The shared text patterns still run over the plain text, and never over the rendering.
- **`area_sqft`** is set only in model space with stated units. Otherwise the area stays in the `Space`'s `dimensions` field, in drawing units, marked unknown.
- **Summary.** Each sheet row has a compact `geometry` object, and the job result has them all in `geometry`. It holds counts, the most common layers and blocks, the caps hit, and the reasons for review.

**Limits, stated:**

- **Nothing interprets geometry.** A closed polyline is an outline with an area. It might be a frame or a symbol, and a `Space` here is not a claim about what it is. Text inside an outline doesn't name it, and nothing pairs a dimension with what it measures.
- **Units aren't inferred.** If `$INSUNITS` is 0, missing, or undefined, units are unknown. `$INSUNITS` is a header value that nothing checks against the coordinates. A paper layout's scale and viewports aren't read, so its units are always unknown.
- **The measured value comes from the dimension's definition points,** not from the geometry it was placed on. A dimension that's out of step with its object isn't noticed. Override text is kept as written, and `<>` in it stands for the measured value.
- **Not read:** external references, block definitions (text and geometry inside a block aren't expanded, though an INSERT's attributes are), ATTDEF defaults, ARC_DIMENSION, LEADER and MULTILEADER, TOLERANCE, HATCH, SPLINE, ELLIPSE, 3D solids, and meshes. These are counted by type where they sit in a layout, and no more. A block that's an external reference is named as one.
- **A polyline counts as closed only by its flag.** One that ends where it starts, without the flag, is an open polyline. A self-crossing outline gets its net area. Extents leave out text outlines, block contents, and bulges.
- **Caps.** At most `upload.dxf_max_items` (default 1000) of each of text items, dimensions, inserts, and closed polylines are kept per layout. Totals and per-layer and per-block counts keep going, and text past the cap stays searchable without its position. The file is still loaded into memory whole, so the cap doesn't bound a very large file's memory use.
- **Damage.** An entity that raises is skipped and counted. The tolerant loader can lose whole sections: a file cut off partway through usually keeps no entities at all, and reports every layout as unread.

**What goes to review:** unknown units on a layout with measures, a cap hit, skipped entities, a damaged file, override text that replaces the measured value, and external references. Each sets `requires_human_review` and appears in the summary.

## Curated ingest

The curated index holds picked sets, not everything on a drive. Run these deliberately, with vLLM stopped if OCR is involved:

```bash
ALIS_CONFIG=spark .venv/bin/python scripts/ingest_corpus.py --preflight
ALIS_CONFIG=spark .venv/bin/python scripts/ingest_corpus.py --project "<folder>"
ALIS_CONFIG=spark .venv/bin/python scripts/ingest_blind.py --full --project "<folder>"
```

Both read only through the source guard. Text is split into 1200-character windows with 150 characters of overlap. Point ids derive from source and chunk, so a re-run replaces rather than duplicates. `ingest_blind.py` also checkpoints per PDF and resumes.

## Exclusions: removed stays removed

Deleting points doesn't stop a document coming back, because its source stays on the read-only drive. A deployment's exclusion list says what must stay out, and both ingest scripts check it before reading a file.

The repository ships no list, only the format, in `config/ingest_exclusions.example.txt`. Keep yours outside the repository and name it as `INGEST_EXCLUSIONS_FILE` in `deploy.config`. The redeploy installs it as `config/ingest_exclusions.txt`, which git ignores, and rolls back if the deployed code can't read it. To use another path, set `ingest_exclusions_file` in `config/deploy.yaml`.

With no list configured, nothing is excluded, and the ingest says so. A configured list that's missing, or any malformed list, stops the ingest.

- `file <sha256 of the bytes>` skips a file anywhere, under any name.
- `path <sha256 of its relative path>` skips one location. It's for a duplicate whose bytes match a copy the index keeps, where a `file` entry would drop both.

The manifest holds hashes only. The map from hash to name stays out of the repository. A missing or malformed manifest stops the ingest, and each skip is logged by name on the operator's console.

**What it doesn't do:** it stops what was reviewed and removed. A scan nobody has reviewed isn't on the list, so a bulk ingest needs a person first:

- Both ingest scripts skip application data, temp files, and profile backups by path. `--include-junk` turns that off.
- A real `--full` over the whole source root refuses to run without `--reviewed`. Run `--dry-run` first, read what it selects, then add the flag. `--project` doesn't need it.

**To remove a document:**

1. Find its points by `source_relpath` and delete them by id.
2. Add its hash to your list, and redeploy or copy the list to `config/ingest_exclusions.txt` on the compute node.
3. Know that deleted points linger in Qdrant's files until compaction, and any snapshot of the collection copies them. If it must be gone from disk, not just from search, recover a snapshot built from a fresh copy of the collection. The runbook has the steps.

## Example field pack

`app/parser/example_fields.py` holds the sheet-prefix table, the field labels, and the callout patterns that `extract.py` uses. They are an example pack for one document family, not part of the parser's design. A deployment adds its own labels in the untracked `config/extraction_labels.local.yaml`, without touching the repository.
