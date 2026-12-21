import app.tools.literature_agent_service as old
from app import literature as new
from app.literature import config, packet, search, service


def test_old_path_reexports_same_objects():
    for name in ["LiteratureAgentConfig", "LiteratureAgentService", "LiteratureJob", "UnknownJobError",
                 "build_literature_query_plan", "query_plan_matches_text", "STAGES", "EXTRACTION_PROFILES"]:
        assert getattr(old, name) is getattr(new, name)
    assert old._enrich_evidence_packet is packet._enrich_evidence_packet
    assert old._rank_evidence_documents is search._rank_evidence_documents


def test_paths_resolve_from_new_location():
    assert config._BACKEND_ROOT.joinpath("app").is_dir()
    assert service._JOB_RUNNER.name == "literature_agent_job_runner.py" and service._JOB_RUNNER.is_file()
