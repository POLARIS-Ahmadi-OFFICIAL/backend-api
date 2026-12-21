"""Settings and storage locations for the literature service. This module owns
`LiteratureAgentConfig` (file and environment loading), the backend path roots,
the allowed pipeline stages and extraction profiles, and the logic that moves
unwritable output folders to a per-user data directory.
"""

from __future__ import annotations

import json
import os
import sys
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

STAGES = {"extract_batch", "vision_pass", "sanitize_summaries", "integrate_and_model", "knowledge_graph", "evidence_packet"}

EXTRACTION_PROFILES = {"none", "hypothesis_support", "general_literature", "pce_stability_modeling"}

_BACKEND_ROOT = Path(__file__).resolve().parents[2]

_STACK_ROOT = _BACKEND_ROOT.parent

_LITERATURE_ROOT = _BACKEND_ROOT / "literature_agent"

_RUNTIME_ROOT = _STACK_ROOT / "runtime" / "literature_agent"


@dataclass
class LiteratureAgentConfig:
    controller: str = str(_LITERATURE_ROOT / "controller" / "literature_agent_full_end_to_end_v21_3_english_sanitizer.py")
    base_csv: str = str(_BACKEND_ROOT / "data" / "Perovskite_database_content_all_data.csv")
    ontology_path: str = str(_LITERATURE_ROOT / "config" / "perovskite_ontology_library_v19.json")
    work_dir: str = str(_RUNTIME_ROOT / "outputs")
    integration_out_dir: str = str(_RUNTIME_ROOT / "integration")
    model_script: str = str(_LITERATURE_ROOT / "models" / "pce_then_stability_same_approach.py")
    model_out_dir: str = str(_RUNTIME_ROOT / "models")
    knowledge_graph_out_dir: str = str(_RUNTIME_ROOT / "knowledge_graph")
    job_dir: str = str(_RUNTIME_ROOT / "jobs")
    python_executable: str = sys.executable
    llm_api_url: str = "http://localhost:11434/v1/chat/completions"
    llm_model: str = "qwen2.5:7b"
    vision_model: str = "qwen2.5vl:7b-q4_K_M"
    evidence_timeout_seconds: float = 180.0
    # Set when work_dir had to move to a writable location: the original folder is
    # still searched read-only, so a corpus shipped with the app is not lost.
    seed_work_dir: str = ""

    @classmethod
    def load(cls, path: str | Path | None = None) -> "LiteratureAgentConfig":
        configured_path = path or os.getenv("POLARIS_LITERATURE_CONFIG")
        config_path = (
            Path(configured_path).expanduser()
            if configured_path
            else _BACKEND_ROOT / "config" / "literature_agent.json"
        )
        payload: dict[str, Any] = {}
        if config_path.exists():
            payload = json.loads(config_path.read_text(encoding="utf-8"))
            path_fields = {
                "controller", "base_csv", "ontology_path", "work_dir",
                "integration_out_dir", "model_script", "model_out_dir",
                "knowledge_graph_out_dir", "job_dir",
            }
            for field_name in path_fields:
                value = payload.get(field_name)
                if value and not Path(str(value)).expanduser().is_absolute():
                    payload[field_name] = str((config_path.parent / str(value)).resolve())
        env_map = {
            "controller": "LITERATURE_AGENT_CONTROLLER",
            "base_csv": "LITERATURE_AGENT_BASE_CSV",
            "ontology_path": "LITERATURE_AGENT_ONTOLOGY",
            "work_dir": "LITERATURE_AGENT_WORK_DIR",
            "integration_out_dir": "LITERATURE_AGENT_INTEGRATION_DIR",
            "model_script": "LITERATURE_AGENT_MODEL_SCRIPT",
            "model_out_dir": "LITERATURE_AGENT_MODEL_DIR",
            "knowledge_graph_out_dir": "LITERATURE_AGENT_KG_DIR",
            "job_dir": "LITERATURE_AGENT_JOB_DIR",
        }
        for field_name, env_name in env_map.items():
            if os.getenv(env_name):
                payload[field_name] = os.environ[env_name]
        return cls(**{key: value for key, value in payload.items() if key in cls.__dataclass_fields__})


_WRITABLE_FIELDS = ("work_dir", "integration_out_dir", "model_out_dir", "knowledge_graph_out_dir", "job_dir")


def default_data_dir() -> Path:
    """Per-user writable folder for LiteratureAgent output when the install folder is read-only."""
    if os.getenv("POLARIS_DATA_DIR"):
        return Path(os.environ["POLARIS_DATA_DIR"]).expanduser() / "literature_agent"
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "POLARIS"
    elif os.name == "nt":
        base = Path(os.getenv("LOCALAPPDATA") or os.getenv("APPDATA") or Path.home()) / "POLARIS"
    else:
        base = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "polaris"
    return base / "literature_agent"


def _is_writable_dir(path: Path) -> bool:
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / f".write_probe_{uuid.uuid4().hex[:8]}"
        probe.write_text("", encoding="utf-8")
        probe.unlink()
        return True
    except OSError:
        return False


def _ensure_writable_paths(config: LiteratureAgentConfig) -> tuple[dict[str, str], list[str]]:
    """Move unwritable output folders under default_data_dir(); never raise."""
    relocated: dict[str, str] = {}
    errors: list[str] = []
    for name in _WRITABLE_FIELDS:
        original = Path(getattr(config, name))
        if _is_writable_dir(original):
            continue
        target = default_data_dir() / original.name
        if not _is_writable_dir(target):
            errors.append(f"{name}: neither {original} nor {target} is writable")
            continue
        setattr(config, name, str(target))
        relocated[name] = str(target)
        if name == "work_dir" and original.is_dir() and not config.seed_work_dir:
            config.seed_work_dir = str(original)
    return relocated, errors
