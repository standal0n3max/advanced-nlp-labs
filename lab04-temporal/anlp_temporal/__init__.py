"""Lab 04 — Temporal: auto-ingesting new files and building topic reports.

The `anlp_temporal` package reliably coordinates two tasks over Labs 01-03:

- **Auto-ingest:** a detector notices completed new files in `workspace/input/` and starts
  a Temporal Workflow that calls the Lab 03 ingestion agent
  (`anlp_nav.ingest.run_ingestion`);
- **Topic reports:** a Temporal Schedule starts a topic-analysis Workflow and publishes a
  separate report document at L0 (`workspace/data/_reports/`).
"""

from __future__ import annotations

__all__ = ["__version__"]

__version__ = "0.1.0"
