import json

import pytest
from pydantic import ValidationError

from app.literature.profiles import UnknownProfileError, list_profiles, load_profile


def test_builtin_profiles():
    assert list_profiles() == ["hypothesis_support", "hypothesis_support_wide"]
    base, wide = load_profile("hypothesis_support"), load_profile("hypothesis_support_wide")
    assert (base.limit, base.max_chars, base.extraction_profile) == (5, 3000, "hypothesis_support")
    assert wide.limit == 10 and wide.model_dump(exclude={"profile_id", "description", "limit"}) == \
        base.model_dump(exclude={"profile_id", "description", "limit"})


def test_unknown_profile_lists_valid_ids():
    with pytest.raises(UnknownProfileError, match="hypothesis_support"):
        load_profile("nope")


def test_profile_id_cannot_traverse():
    with pytest.raises(UnknownProfileError):
        load_profile("../literature_agent")


def test_directory_override_and_validation(tmp_path, monkeypatch):
    monkeypatch.setenv("POLARIS_LITERATURE_PROFILES_DIR", str(tmp_path))
    valid = {"description": "d", "limit": 1, "max_chars": 1000, "extraction_profile": "none"}
    (tmp_path / "mine.json").write_text(json.dumps(valid), encoding="utf-8")
    assert list_profiles() == ["mine"]
    assert load_profile("mine").profile_id == "mine"

    for bad in ({"limit": 0}, {"limit": 21}, {"max_chars": 999}, {"max_chars": 50001},
                {"extraction_profile": "made_up"}):
        (tmp_path / "mine.json").write_text(json.dumps({**valid, **bad}), encoding="utf-8")
        with pytest.raises(ValidationError, match=next(iter(bad))):
            load_profile("mine")
