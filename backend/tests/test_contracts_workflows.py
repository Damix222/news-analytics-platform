import pytest
from pydantic import ValidationError

from app.contracts import (
    ActorContext, AgentTrace, AnalysisStatus, CompaniesQuery, CreateAnalysis,
    CreateQuestion, ErrorResponse, GraphQuery, JobAccepted, JobStatus, NewsQuery,
    NewsRefreshResult, QuestionStatus, TaskError,
)


@pytest.mark.parametrize("state", ["queued", "planning", "running", "verifying", "completed", "failed"])
def test_analysis_states(contract_json, state):
    data = contract_json("analysis-completed" if state == "completed" else "analysis-queued")
    data["status"] = state
    if state == "failed":
        data["error"] = {"code": "future_domain_error", "message": "Synthetic failure"}
    assert AnalysisStatus.model_validate(data).status == state


@pytest.mark.parametrize("state", ["queued", "planning", "running", "verifying", "failed"])
def test_insight_only_after_completion(contract_json, state):
    data = contract_json("analysis-completed")
    data["status"] = state
    with pytest.raises(ValidationError):
        AnalysisStatus.model_validate(data)


def test_completed_requires_insight_and_matching_envelope(contract_json):
    data = contract_json("analysis-queued")
    data["status"] = "completed"
    with pytest.raises(ValidationError):
        AnalysisStatus.model_validate(data)
    for field, value in [("analysis_id", "other"), ("llm_mode", "live")]:
        data = contract_json("analysis-completed")
        data["insight"][field] = value
        with pytest.raises(ValidationError):
            AnalysisStatus.model_validate(data)


@pytest.mark.parametrize("mode", ["live", "mock", "replay"])
def test_llm_modes(contract_json, mode):
    data = contract_json("analysis-completed")
    data["llm_mode"] = data["insight"]["llm_mode"] = mode
    assert AnalysisStatus.model_validate(data).llm_mode == mode


@pytest.mark.parametrize("fixture,model,field,value", [
    ("analysis-queued", AnalysisStatus, "llm_mode", "auto"),
    ("analysis-queued", AnalysisStatus, "status", "done"),
    ("analysis-queued", AnalysisStatus, "created_at", "2026-10-20T12:00:00"),
    ("analysis-queued", AnalysisStatus, "updated_at", "2026-10-20T12:00:00"),
    ("analysis-completed", AnalysisStatus, "error", {"error": {"code": "x", "message": "x"}, "request_id": "x"}),
    ("agent-trace", AgentTrace, "phase", "thinking"),
    ("agent-trace", AgentTrace, "status", "completed"),
    ("agent-trace", AgentTrace, "step_index", -1),
    ("agent-trace", AgentTrace, "started_at", "2026-10-20T12:00:00"),
    ("agent-trace", AgentTrace, "finished_at", "2026-10-20T12:00:00"),
    ("actor-ceo", ActorContext, "role", "admin"),
    ("actor-ceo", ActorContext, "allowed_company_ids", [123]),
    ("job-accepted", JobAccepted, "status", "running"),
    ("job-completed", JobStatus, "status", "done"),
    ("question-queued", QuestionStatus, "status", "verifying"),
    ("news-refresh-result", NewsRefreshResult, "imported", -1),
])
def test_workflow_invalid_values(contract_json, fixture, model, field, value):
    data = contract_json(fixture)
    data[field] = value
    with pytest.raises(ValidationError):
        model.model_validate(data)


@pytest.mark.parametrize("phase", ["planning", "tool_call", "verification", "revision", "finalization"])
@pytest.mark.parametrize("status", ["started", "succeeded", "failed"])
def test_trace_phases_and_statuses(contract_json, phase, status):
    data = contract_json("agent-trace")
    data.update(phase=phase, status=status, finished_at=None, error_code=None)
    assert AgentTrace.model_validate(data).phase == phase


@pytest.mark.parametrize("state", ["queued", "running", "completed", "failed"])
def test_job_and_question_states(contract_json, state):
    for fixture, model in [("job-completed", JobStatus), ("question-queued", QuestionStatus)]:
        data = contract_json(fixture)
        data["status"] = state
        if model is QuestionStatus and state == "completed":
            data["answer"] = "Synthetic answer"
            data["claim_refs"] = ["claim_demo_news"]
        assert model.model_validate(data).status == state


@pytest.mark.parametrize("text", ["", " \n ", "a" * 2001])
def test_question_limits(text):
    with pytest.raises(ValidationError):
        CreateQuestion(question=text)


def test_question_strip_and_maximum():
    assert CreateQuestion(question="  Question?  ").question == "Question?"
    assert len(CreateQuestion(question="a" * 2000).question) == 2000


@pytest.mark.parametrize("extra", ["role", "actor_id", "allowed_company_ids"])
def test_analysis_does_not_accept_actor_override(contract_json, extra):
    data = contract_json("create-analysis")
    data[extra] = "untrusted"
    with pytest.raises(ValidationError):
        CreateAnalysis.model_validate(data)


def test_scope_group_is_reserved_in_dto_and_defaults():
    # P0 rejection with HTTP 409 is a future service rule, not a DTO enum change.
    assert CreateAnalysis(company_id="U_DEMO_001", news_id="news_demo_001").scope == "company"
    assert CreateAnalysis(company_id="U_DEMO_001", news_id="news_demo_001", scope="group").scope == "group"
    assert GraphQuery().limit == 10
    assert CompaniesQuery().limit == 20
    assert CompaniesQuery().large_only is True
    assert NewsQuery(company_id="U_DEMO_001").ranking_as_of is None


def test_error_codes_remain_extensible(contract_json):
    assert TaskError(code="future_domain_error", message="Synthetic").code == "future_domain_error"
    data = contract_json("error-response")
    data["error"]["code"] = "future_domain_error"
    assert ErrorResponse.model_validate(data).error.code == "future_domain_error"


def test_generic_job_results_do_not_invent_fields():
    assert JobStatus(job_id="job_demo_other", status="completed", result={"future_result": [1, None]}, error=None).result == {"future_result": [1, None]}


def test_query_models_accept_http_string_values():
    query = CompaniesQuery.model_validate({"limit": "10", "offset": "20", "large_only": "false"})
    assert (query.limit, query.offset, query.large_only) == (10, 20, False)
    assert GraphQuery.model_validate({"limit": "5"}).limit == 5
    assert NewsQuery.model_validate({"company_id": "U_DEMO_001", "limit": "5"}).limit == 5


def test_question_completed_requires_answer(contract_json):
    data = contract_json("question-queued")
    data["status"] = "completed"
    with pytest.raises(ValidationError):
        QuestionStatus.model_validate(data)
