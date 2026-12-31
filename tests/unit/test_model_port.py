"""TEST-MDL-01 / 02 / 05 / 08 / 09 / 10 / 11 — ModelPort, FakeModel, catalog."""

from __future__ import annotations

import ast
from pathlib import Path

from adapters.local.fake_model import FakeModel
from src.domain.statuses import TravelerStatus
from src.domain.traveler import DigitalTraveler
from src.policies.model_step import ModelStepConfig, run_model_step
from src.policies.station_catalog import STATION_CATALOG, validate_catalog_record
from src.ports.llm import LlmPort, ModelBackedLlm, NullLlm
from src.ports.model import ModelError, ModelPort, ModelRequest, ModelResponse
from src.ports.variable_resolver import KernelVariableResolver

REPO = Path(__file__).resolve().parents[2]
SRC = REPO / "src"
PORT_FILE = SRC / "ports" / "model.py"

FORBIDDEN_IMPORT_ROOTS = {
    "adapters",
    "httpx",
    "requests",
    "aiohttp",
    "urllib3",
    "boto3",
    "botocore",
}


def _imported_modules(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.append(node.module)
    return names


def _traveler(**payload) -> DigitalTraveler:
    return DigitalTraveler(
        traveler_id="trv_mdl",
        workflow_id="model_branch",
        sdd_id="DES-0014",
        status=TravelerStatus.ACCEPTED,
        payload=dict(payload),
    )


def test_mdl_01_model_port_exists_and_llm_port_still_returns_str():
    """
    TEST-MDL-01 / AC-MDL-01 / DES-0014-A / Q-MDL-1
    Given src/ports/model.py and the existing LlmPort
    When the protocols are inspected
    Then ModelPort.complete(request) exists and LlmPort.complete(prompt) still returns str
    """
    # Given / When
    assert PORT_FILE.is_file()
    model: ModelPort = FakeModel(default="ok")
    llm: LlmPort = NullLlm()
    facade: LlmPort = ModelBackedLlm(model)
    # Then
    response = model.complete(ModelRequest(model_id="fake", prompt="hi"))
    assert isinstance(response, ModelResponse)
    assert llm.complete("hello") == ""
    assert isinstance(facade.complete("hello"), str)
    assert facade.complete("hello") == "ok"


def test_mdl_01_src_has_no_provider_or_http_client_imports():
    """
    TEST-MDL-01 / AC-MDL-01 (+ TEST-0010 family)
    Given all Python modules under src/
    When imports are scanned
    Then no provider SDK or HTTP client is imported
    """
    offenders: list[str] = []
    for path in SRC.rglob("*.py"):
        for mod in _imported_modules(path):
            root = mod.split(".", 1)[0]
            if root in FORBIDDEN_IMPORT_ROOTS:
                offenders.append(f"{path.relative_to(REPO)} imports {mod}")
    assert offenders == []


def test_mdl_02_fake_records_request_fields_and_returns_response():
    """
    TEST-MDL-02 / AC-MDL-02
    Given FakeModel
    When complete is called with model id, messages, max tokens, temperature, timeout
    Then the fake records those fields and returns a ModelResponse
    """
    # Given
    fake = FakeModel(scripts={"ping": "pong"}, latency_ms=7)
    request = ModelRequest(
        model_id="scripted-1",
        messages=[{"role": "user", "content": "ping"}],
        max_tokens=32,
        temperature=0.2,
        timeout_s=15,
    )
    # When
    response = fake.complete(request)
    # Then
    assert response.text == "pong"
    assert response.model_id == "scripted-1"
    assert fake.calls[-1].model_id == "scripted-1"
    assert fake.calls[-1].max_tokens == 32
    assert fake.calls[-1].temperature == 0.2
    assert fake.calls[-1].timeout_s == 15
    assert fake.calls[-1].messages[0].content == "ping"


def test_mdl_05_usage_artifact_and_notes_omit_prompt_and_completion():
    """
    TEST-MDL-05 / AC-MDL-05 / DES-0014-C / Q-MDL-2
    Given a completion with usage
    When model_step finishes
    Then the traveler has ArtifactRef(kind=model_usage) and notes omit prompt and completion
    """
    # Given
    prompt = "Summarize the ticket"
    completion = "secret-looking-completion-body"
    fake = FakeModel(
        scripts={prompt: completion},
        usage={"input_tokens": 3, "output_tokens": 5, "total_tokens": 8},
        latency_ms=11,
    )
    traveler = _traveler(vars={"ticket": "alpha"})
    config = ModelStepConfig(
        model_id="scripted-1",
        prompt_template=prompt,
        output_key="summary",
    )
    # When
    out = run_model_step(
        traveler,
        station_id="model_a",
        config=config,
        model=fake,
        resolver=KernelVariableResolver(),
    )
    # Then
    kinds = [ref.kind for ref in out.artifact_refs]
    assert "model_usage" in kinds
    notes = " ".join(event.notes for event in out.routing_history)
    audit = " ".join(event.detail for event in out.audit)
    blob = notes + " " + audit
    assert "latency_ms=11" in blob
    assert "total_tokens=8" in blob
    assert prompt not in blob
    assert completion not in blob
    assert out.payload["summary"] == completion
    assert out.payload["vars"]["summary"] == completion


def test_mdl_08_seeded_secret_absent_from_errors_notes_and_usage():
    """
    TEST-MDL-08 / AC-MDL-08
    Given a secret seeded into a resolved prompt and echoed by a faulty fake error
    When the station runs
    Then the secret is absent from errors, notes, usage artifacts, and metric labels
    """
    # Given
    secret = "sk-live-model-secret-xyz"
    fake = FakeModel(
        error=ModelError("transport", f"upstream failed token={secret}"),
        secrets={"MODEL_KEY": secret},
    )
    traveler = _traveler(vars={"api_token": secret, "name": "Ada"})
    config = ModelStepConfig(
        model_id="scripted-1",
        prompt_template="Hello {{name}} {{api_token}}",
        output_key="summary",
        secret_refs=["MODEL_KEY"],
    )
    # When
    out = run_model_step(
        traveler,
        station_id="model_a",
        config=config,
        model=fake,
        resolver=KernelVariableResolver(),
        secrets={"MODEL_KEY": secret},
    )
    # Then
    blob = " ".join(
        [
            *(event.notes for event in out.routing_history),
            *(event.detail for event in out.audit),
            *(ref.uri + (ref.digest or "") for ref in out.artifact_refs),
            str(out.last_defect.details if out.last_defect else ""),
        ]
    )
    assert secret not in blob
    assert out.status == TravelerStatus.ESCALATED


def test_mdl_09_fake_model_is_deterministic():
    """
    TEST-MDL-09 / AC-MDL-09
    Given the same FakeModel script twice
    When complete is called
    Then responses, usage, and call log match
    """
    # Given
    kwargs = dict(
        scripts={"ping": "pong"},
        usage={"input_tokens": 1, "output_tokens": 1, "total_tokens": 2},
        latency_ms=4,
    )
    request = ModelRequest(model_id="scripted-1", prompt="ping")
    # When
    first = FakeModel(**kwargs)
    second = FakeModel(**kwargs)
    a = first.complete(request)
    b = second.complete(request)
    # Then
    assert a.model_dump() == b.model_dump()
    assert [c.prompt_text() for c in first.calls] == [c.prompt_text() for c in second.calls]


def test_mdl_10_missing_secret_is_auth_error_without_echoing_value():
    """
    TEST-MDL-10 / AC-MDL-10
    Given secret_refs=["MODEL_KEY"] and a missing secret
    When the fake is asked to complete
    Then ModelError(auth) and the error text does not include a key value
    """
    # Given
    fake = FakeModel(default="ok", secrets={})
    request = ModelRequest(
        model_id="scripted-1",
        prompt="ping",
        secret_refs=["MODEL_KEY"],
    )
    # When / Then
    try:
        fake.complete(request)
        raise AssertionError("expected ModelError")
    except ModelError as err:
        assert err.code == "auth"
        assert "MODEL_KEY" in err.message or "secret" in err.message.lower()
        assert "sk-" not in err.message


def test_mdl_11_catalog_records_match_des_0012_shape():
    """
    TEST-MDL-11 / AC-CAT-01 / Q-CAT-1
    Given catalog records for model_step, agent_step, branch
    When validated against §5.6
    Then required catalog keys and config field keys are present
    """
    # Given / When / Then
    ids = {record["id"] for record in STATION_CATALOG}
    assert ids == {"model_step", "agent_step", "branch"}
    for record in STATION_CATALOG:
        validate_catalog_record(record)
