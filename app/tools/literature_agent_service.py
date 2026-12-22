"""Backward-compatible import path for the literature service. The code now lives
in the `app.literature` package; this module only re-exports every name the old
single-file module exposed, so new code should import from `app.literature`.
"""

# ruff: noqa: F401  (every import here is a deliberate re-export)
from __future__ import annotations

# Standard-library names the old module exposed as attributes.
import csv
import difflib
import hashlib
import json
import math
import os
import re
import signal
import subprocess
import sys
import time
import uuid
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from app.literature.config import (
    _BACKEND_ROOT,
    _LITERATURE_ROOT,
    _RUNTIME_ROOT,
    _STACK_ROOT,
    _WRITABLE_FIELDS,
    EXTRACTION_PROFILES,
    STAGES,
    LiteratureAgentConfig,
    _ensure_writable_paths,
    _is_writable_dir,
    default_data_dir,
)
from app.literature.jobs import (
    _LIVE_PROCESSES,
    LiteratureJob,
    UnknownJobError,
    _pid_exists,
    _windows_pid_alive,
)
from app.literature.packet import (
    _as_text_list,
    _enrich_evidence_packet,
    _latest_evidence_packet,
    _summary_payload_for_paper,
)
from app.literature.search import (
    _ONTOLOGY_CACHE,
    _SUMMARY_CACHE,
    EVIDENCE_QUERY_STOPWORDS,
    QUERY_GENERIC_CONCEPTS,
    QUERY_GENERIC_MATCHES,
    QUERY_GENERIC_TERMS,
    _build_external_search_query,
    _evidence_terms,
    _excerpt,
    _load_ontology_alias_groups,
    _mtime,
    _normalize_query,
    _normalized_phrase,
    _ontology_alias_groups,
    _phrase_present,
    _rank_evidence_documents,
    _read_summaries_cached,
    _title_from_summary,
    build_literature_query_plan,
    query_plan_matches_text,
)
from app.literature.service import (
    _METADATA_CACHE,
    LiteratureAgentService,
    _file_count,
)

try:
    from app.tools.agent_contract import AgentResult, AgentTask
except ImportError:
    from agent_contract import AgentResult, AgentTask
