"""Public interface of the literature evidence package. This module owns nothing of
its own: it re-exports the names other code should import, while the submodules
`config`, `jobs`, `search`, `packet` and `service` hold the implementation.
"""

from app.literature.config import (
    EXTRACTION_PROFILES,
    STAGES,
    LiteratureAgentConfig,
    default_data_dir,
)
from app.literature.jobs import LiteratureJob, UnknownJobError
from app.literature.search import build_literature_query_plan, query_plan_matches_text
from app.literature.service import LiteratureAgentService

__all__ = [
    "EXTRACTION_PROFILES",
    "STAGES",
    "LiteratureAgentConfig",
    "LiteratureAgentService",
    "LiteratureJob",
    "UnknownJobError",
    "build_literature_query_plan",
    "default_data_dir",
    "query_plan_matches_text",
]
