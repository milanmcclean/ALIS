"""Live document upload: streamed spool, per-session index, incremental per-sheet analysis.

An upload never touches the curated knowledge base. See docs/WORKFLOWS.md.
This package root imports nothing heavy, so sheet-worker processes start quickly.
"""
