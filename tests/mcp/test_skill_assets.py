"""The evidence-review skill and its eval cases stay in step with the tool's schema."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from app.literature.schemas import EvidencePacket

SKILL_DIR = Path(__file__).resolve().parents[2] / "skills" / "evidence-review"
STATUSES = {"strong", "weak", "none", "source_unavailable"}


def _skill_parts() -> tuple[dict, str]:
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    assert text.startswith("---\n"), "SKILL.md must start with YAML frontmatter"
    frontmatter, body = text[4:].split("\n---\n", 1)
    return yaml.safe_load(frontmatter), body


def _cases() -> list[dict]:
    return json.loads((SKILL_DIR / "evals" / "cases.json").read_text(encoding="utf-8"))


def test_skill_frontmatter():
    frontmatter, _ = _skill_parts()
    assert frontmatter["name"] == "evidence-review"
    assert frontmatter["description"].strip()


def test_skill_names_the_tool_and_every_status():
    _, body = _skill_parts()
    assert "literature_get_evidence" in body
    for status in STATUSES:
        assert f"`{status}`" in body


def test_eval_cases_cover_each_status_with_valid_packets():
    cases = _cases()
    statuses = []
    for case in cases:
        packet = EvidencePacket.model_validate(case["packet"])
        assert packet.coverage.status == case["status"]
        assert case["question"].strip()
        assert case["must_include"] and case["must_not_include"]
        statuses.append(packet.coverage.status)
    assert sorted(statuses) == sorted(STATUSES)
