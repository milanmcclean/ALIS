"""Isolated quality-engineering helpers for ALIS.

These modules start disposable Redis and Qdrant instances, refuse production
endpoints, and never write into the source tree. They are not a substitute for
the production compute stack.
"""
