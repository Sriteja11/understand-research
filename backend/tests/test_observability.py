import pytest
from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app.observability import (
    get_langfuse_client,
    trace_context,
    propagate_trace_attributes,
    record_score,
    get_trace_id,
    is_tracing_enabled
)

client = TestClient(app)

def test_health_check_includes_langfuse():
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert "langfuse_observability" in data
    assert data["langfuse_observability"] in ("connected", "disabled")

def test_trace_context_manager():
    with trace_context(name="unit-test-span", as_type="span", input={"test": "input"}) as span:
        assert span is not None
        span.update(output={"test": "output"})

def test_trace_hierarchy_and_propagation():
    with trace_context(name="unit-test-root", as_type="span", input={"q": "test"}) as root:
        with propagate_trace_attributes(session_id="test-session-123", tags=["test-tag"]):
            tid = get_trace_id()
            with trace_context(name="unit-test-child", as_type="retriever", input={"q": "test"}) as child:
                child.update(output=[{"doc": "test.pdf"}])
        root.update(output={"answer": "ok"})
    # Verify execution completes without error

def test_chat_feedback_endpoint():
    response = client.post(
        "/chat/feedback",
        json={
            "trace_id": "test-trace-12345",
            "name": "user_feedback",
            "value": 1.0,
            "comment": "Great accurate citation!"
        }
    )
    assert response.status_code == 200
    data = response.json()
    assert data["trace_id"] == "test-trace-12345"
    assert data["score"] == 1.0
    assert data["status"] in ("success", "skipped")

