"""Named study profiles for literature retrieval. This module owns the profile
shape, the lookup of one JSON file per profile (the file name is the profile ID)
in `config/literature_profiles/` or in the folder named by
`POLARIS_LITERATURE_PROFILES_DIR`, and the error for an unknown profile ID.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

from pydantic import BaseModel, Field, field_validator

from app.literature.config import _BACKEND_ROOT, EXTRACTION_PROFILES

_PROFILE_ID = re.compile(r"[a-z0-9_]+")


class UnknownProfileError(ValueError):
    pass


class LiteratureProfile(BaseModel):
    """One study profile. Every field except `profile_id` (the file name) is required.

    `extraction_profile` is reserved: it is validated but not yet used, and
    retrieval always runs with "hypothesis_support".
    """

    profile_id: str
    description: str
    limit: int = Field(ge=1, le=20)
    max_chars: int = Field(ge=1000, le=50000)
    extraction_profile: str = Field(description="Reserved: validated but not yet used by retrieval")

    @field_validator("extraction_profile")
    @classmethod
    def _known_extraction_profile(cls, value: str) -> str:
        if value not in EXTRACTION_PROFILES:
            raise ValueError(f"extraction_profile must be one of {sorted(EXTRACTION_PROFILES)}")
        return value


def _profiles_dir() -> Path:
    override = os.getenv("POLARIS_LITERATURE_PROFILES_DIR")
    return Path(override).expanduser() if override else _BACKEND_ROOT / "config" / "literature_profiles"


def list_profiles() -> list[str]:
    return sorted(path.stem for path in _profiles_dir().glob("*.json") if _PROFILE_ID.fullmatch(path.stem))


def load_profile(profile_id: str) -> LiteratureProfile:
    # Membership in list_profiles() also blocks path traversal: no path is built from an unchecked ID.
    if not _PROFILE_ID.fullmatch(profile_id) or profile_id not in list_profiles():
        raise UnknownProfileError(
            f"unknown literature profile {profile_id!r}; valid profile IDs: {', '.join(list_profiles())}"
        )
    payload = json.loads((_profiles_dir() / f"{profile_id}.json").read_text(encoding="utf-8"))
    return LiteratureProfile.model_validate({**payload, "profile_id": profile_id})
