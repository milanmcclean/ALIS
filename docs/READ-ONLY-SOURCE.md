# HARD REQUIREMENT: source files must reach the Spark READ-ONLY

**Promise to the organization: the AI cannot alter source files. This holds STRUCTURALLY, not by good code.**

## Two enforced layers
- **Layer 1 — OS read-only mount (primary).** `source_root` is a READ-ONLY mount. Any write fails
  with `EROFS` at the syscall, regardless of code, agent, or bug. Verified: real write → errno 30.
- **Layer 2 — code confinement (hard rule, no bypass).** Every source read goes through
  `app.security.resolve_source_path(path, cfg)`, which realpaths the target (symlink-escape-proof)
  and HARD-FAILS (`SourceAccessError`) on anything outside `source_root`. Enforced in
  `document_reader` and `extract_document_set`. There is NO disable flag.

## INSTALL-TIME REQUIREMENT (without this, the guarantee does NOT hold)
1. The organization's live files (2TB drive, network share, project dirs) MUST be presented to the Spark
   **READ-ONLY**: mount the 2TB drive `-o ro`, or the share `ro`. Never a read-write path.
2. Point `config.spark.yaml: source_root` at that read-only mount.
3. NEVER stage the organization's files onto a read-write path the platform can reach. The read-only mount
   IS the source boundary.
4. The organization's source files reach the Spark only via that read-only mount — not a writable drop.
   Documents uploaded through the app are separate: they're copies a user chose to send, spooled
   under `data/uploads/` and read through `resolve_upload_path`. They never touch `source_root`.

## What breaks the guarantee (do NOT do)
- Mounting the source read-write "for convenience".
- Adding a write-capable agent that opens files WITHOUT resolve_source_path().
- Pointing source_root at a directory the platform also writes to (processed/, knowledge_base/).

Verified end to end: write under source_root -> EROFS; job pointing outside root ->
SOURCE ACCESS DENIED (legible, logged); symlink/traversal escape -> refused; read under root -> OK.
