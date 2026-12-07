"""Registries, the tool box and the HTTP API, with a scripted LLM backend (no model calls)."""

import json

import pytest
from fastapi.testclient import TestClient

import llm
from api import create_app
from conftest import SAMPLES
from toolbox import ToolContext, Toolbox
from workspace import ModelRegistry, WorkspaceRegistry

HOUSING = (SAMPLES / "sensor_housing.step").read_bytes()
PLATE = (SAMPLES / "hole_plate.step").read_bytes()


# --------------------------------------------------------------------------- registries

def test_same_file_is_parsed_once(tmp_path):
    models = ModelRegistry(tmp_path)
    a = models.load(HOUSING, "housing.step")
    b = models.load(HOUSING, "copy of housing.step")
    assert a == b and models.get(a) is models.get(b)
    assert models.load(PLATE, "plate.step") != a


def test_unreadable_file_leaves_nothing_behind(tmp_path):
    models = ModelRegistry(tmp_path)
    with pytest.raises(ValueError):
        models.load(b"ISO-10303-21; not really", "broken.step")
    assert list(tmp_path.iterdir()) == []


def test_workspaces_are_separate_and_evict_unused_models(tmp_path):
    models = ModelRegistry(tmp_path)
    reg = WorkspaceRegistry(models, max_workspaces=2)
    housing = models.load(HOUSING, "h.step")
    w1, w2 = reg.create(housing, "h.step"), reg.create(housing, "h.step")
    assert w1.id != w2.id and reg.model(w1) is reg.model(w2)
    plate = models.load(PLATE, "p.step")
    reg.create(plate, "p.step")
    reg.create(plate, "p.step")                          # evicts both housing workspaces
    with pytest.raises(KeyError):
        reg.get(w1.id)
    with pytest.raises(KeyError):
        models.get(housing)                              # no workspace uses it any more


def test_toolbox_runs_tools_and_reports_errors(housing):
    tools = Toolbox(ToolContext(housing, "ws"))
    names = [s["name"] for s in tools.specs()]
    assert names == sorted(names) and "wall_thickness" in names
    assert len(json.loads(tools.call("get_features", {"of": "solid:1", "kind": "hole"}))) == 7
    assert "Unknown tool" in json.loads(tools.call("nope", {}))["error"]
    assert "Unknown reference" in json.loads(tools.call("get_faces", {"of": "solid:99"}))["error"]


# --------------------------------------------------------------------------- HTTP API

class ScriptedBackend(llm.LLMBackend):
    """Calls one tool, then answers with how many turns this conversation has had."""
    name = "scripted"

    async def run_turn(self, message, conversation, *, tools, system_prompt, role=llm.CHAT, max_tool_calls=10):
        conversation.data["turns"] = conversation.data.get("turns", 0) + 1
        result = tools.call("list_solids", {})
        yield {"type": "tool_result", "id": "t1", "isError": False, "text": result}
        yield {"type": "text", "text": f"turn {conversation.data['turns']}"}
        yield {"type": "done", "isError": False}

    async def complete(self, prompt, *, system_prompt, role=llm.SUMMARY):
        yield {"type": "text", "text": "summary"}
        yield {"type": "done", "isError": False}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "get_backend", lambda role=llm.CHAT: ScriptedBackend())
    models = ModelRegistry(tmp_path)
    return TestClient(create_app(models, WorkspaceRegistry(models), tool_token="test-token"))


def workspace(client, ws_id):
    return client.app.state.workspaces.get(ws_id)


def upload(client, data=HOUSING, name="sensor_housing.step") -> dict:
    res = client.post("/api/workspaces", files={"file": (name, data)})
    assert res.status_code == 200, res.text
    return res.json()


def events(res) -> list[dict]:
    return [json.loads(line[6:]) for line in res.text.splitlines() if line.startswith("data: ")]


def test_upload_returns_a_workspace_with_mesh_and_tree(client):
    data = upload(client)
    assert data["workspaceId"] and data["faceCount"] == 42 and len(data["faces"]) == 42
    faces = client.get(f"/api/workspaces/{data['workspaceId']}/faces?ids=1,2").json()
    assert [f["face_id"] for f in faces] == [1, 2]


def test_bad_uploads_are_rejected(client):
    assert client.post("/api/workspaces", files={"file": ("x.txt", b"hi")}).status_code == 400
    assert client.post("/api/workspaces", files={"file": ("x.step", b"junk")}).status_code == 400


def test_unknown_workspace_is_404(client):
    res = client.post("/api/workspaces/nope/chat", json={"message": "hi"})
    assert res.status_code == 404 and "Drop the file in again" in res.json()["detail"]


def test_two_tabs_on_one_file_keep_separate_conversations(client):
    a, b = upload(client)["workspaceId"], upload(client)["workspaceId"]
    for _ in range(2):
        last_a = events(client.post(f"/api/workspaces/{a}/chat", json={"message": "hi"}))
    last_b = events(client.post(f"/api/workspaces/{b}/chat", json={"message": "hi"}))
    assert {"type": "text", "text": "turn 2"} in last_a
    assert {"type": "text", "text": "turn 1"} in last_b
    tool = next(e for e in last_b if e["type"] == "tool_result")
    assert json.loads(tool["text"])[0]["name"] == "SENSOR-HOUSING-120x80"


def test_workflow_run_streams_results_and_feeds_the_next_chat(client):
    ws = upload(client)["workspaceId"]
    res = client.post(f"/api/workspaces/{ws}/workflows/run", json={"name": "hole-spacing", "solids": [1]})
    result = next(e for e in events(res) if e["type"] == "workflow_result")
    assert result["error"] is None and len(result["table"]) == 2
    assert workspace(client, ws).last_workflow["workflow"]["name"] == "hole-spacing"
    client.post(f"/api/workspaces/{ws}/chat", json={"message": "why?"})
    assert workspace(client, ws).last_workflow is None              # used once


def test_workflow_with_missing_inputs_asks_for_them(client):
    ws = upload(client)["workspaceId"]
    res = client.post(f"/api/workspaces/{ws}/workflows/run", json={"name": "hole-spacing"})
    assert res.status_code == 422 and res.json()["missing"][0]["name"] == "solid"


def test_tool_endpoint_needs_the_token(client):
    ws = upload(client)["workspaceId"]
    url = f"/api/workspaces/{ws}/tools/list_solids"
    # TestClient's peer is "testclient", not loopback: refused before the token is even read.
    assert client.post(url, json={}, headers={"X-Tool-Token": "test-token"}).status_code == 403
    # Refused before the workspace is looked up: outsiders can't probe which IDs exist.
    assert client.post("/api/workspaces/nope/tools/list_solids", json={}).status_code == 403


# --------------------------------------------------------------------------- services, no HTTP

def test_chat_message_carries_selection_and_last_run_once(housing):
    from services import chat
    from workspace import Workspace
    ws = Workspace(id="w", model_id="m", name="h.step", last_workflow={"workflow": {"name": "x"}})
    text = chat.compose_message(ws, housing, "why?", faces=[1], solids=[1])
    assert "Faces selected" in text and "Solids selected" in text and "Last workflow run" in text
    assert ws.last_workflow is None
    assert "Last workflow run" not in chat.compose_message(ws, housing, "and now?", [], [])


def test_tool_files_are_served_by_exact_name_only(client):
    assert client.get("/api/exports/..%2Fsecrets.csv").status_code == 404
    assert client.get("/api/thickness/anything.json").status_code == 404
