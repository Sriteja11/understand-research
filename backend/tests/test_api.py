import pytest
from fastapi.testclient import TestClient
from backend.app.main import app
from backend.app.db.database import init_db

@pytest.fixture(scope="module", autouse=True)
def setup_test_environment():
    init_db()

def test_health_endpoint():
    client = TestClient(app)
    res = client.get("/health")
    assert res.status_code == 200
    data = res.json()
    assert data["status"] == "healthy"

def test_sessions_lifecycle():
    client = TestClient(app)
    # Create session with JSON body title
    create_res = client.post("/sessions", json={"title": "Test Session"})
    assert create_res.status_code == 200
    assert create_res.json()["title"] == "Test Session"
    sid = create_res.json()["id"]

    # Create session with query parameter fallback and blank title default
    q_res = client.post("/sessions?title=Query+Title")
    assert q_res.status_code == 200
    assert q_res.json()["title"] == "Query Title"
    q_sid = q_res.json()["id"]

    blank_res = client.post("/sessions", json={"title": "   "})
    assert blank_res.status_code == 200
    assert blank_res.json()["title"] == "New Research Session"
    blank_sid = blank_res.json()["id"]

    # List sessions
    list_res = client.get("/sessions")
    assert list_res.status_code == 200
    ids = [s["id"] for s in list_res.json()]
    assert sid in ids

    # Get session details
    detail_res = client.get(f"/sessions/{sid}")
    assert detail_res.status_code == 200
    assert detail_res.json()["id"] == sid
    assert detail_res.json()["title"] == "Test Session"

    # Delete sessions
    for target_sid in (sid, q_sid, blank_sid):
        del_res = client.delete(f"/sessions/{target_sid}")
        assert del_res.status_code == 200

    # Deleting nonexistent session returns 404
    missing_del = client.delete("/sessions/nonexistent_session_id")
    assert missing_del.status_code == 404

def test_documents_list():
    client = TestClient(app)
    res = client.get("/documents")
    assert res.status_code == 200
    assert isinstance(res.json(), list)

def test_chat_empty_query_rejected():
    client = TestClient(app)
    res = client.post("/chat/sync", json={"message": "   "})
    assert res.status_code == 400

def test_spa_browser_routes():
    client = TestClient(app)
    # Direct browser navigation to /documents with Accept: text/html
    res = client.get("/documents", headers={"accept": "text/html,application/xhtml+xml"})
    assert res.status_code == 200
    assert "<!doctype html>" in res.text.lower() or "<html" in res.text.lower()

    # Direct browser navigation to /evaluation with Accept: text/html
    res_eval = client.get("/evaluation", headers={"accept": "text/html,application/xhtml+xml"})
    assert res_eval.status_code == 200
    assert "<!doctype html>" in res_eval.text.lower() or "<html" in res_eval.text.lower()

    # Browser navigation to /chat/sess_123
    res_chat = client.get("/chat/sess_123")
    assert res_chat.status_code == 200
    assert "<!doctype html>" in res_chat.text.lower() or "<html" in res_chat.text.lower()

    # API call to /documents with Accept: application/json returns JSON list
    res_api = client.get("/documents", headers={"accept": "application/json"})
    assert res_api.status_code == 200
    assert isinstance(res_api.json(), list)


def test_spa_path_traversal_blocked():
    client = TestClient(app)
    for bad_path in ["/../../.env", "/../requirements.txt", "/..%2f..%2frequirements.txt"]:
        res = client.get(bad_path, headers={"accept": "*/*"})
        assert res.status_code in (200, 404)
        assert "fastapi>=" not in res.text
        assert "OPENROUTER_API_KEY" not in res.text


def test_evaluation_get_does_not_load_chat_models_and_validates_limit(monkeypatch):
    import backend.app.services.evaluation_service as eval_mod

    eval_mod._default_eval_service = None

    def _boom():
        raise AssertionError("get_chat_service should not be called by GET /evaluation")

    monkeypatch.setattr(eval_mod, "get_chat_service", _boom)

    client = TestClient(app)
    res = client.get("/evaluation")
    assert res.status_code == 200

    bad_limit = client.post("/evaluation/run?limit=0")
    assert bad_limit.status_code == 422

    eval_mod._default_eval_service = None

