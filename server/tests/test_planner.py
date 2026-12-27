"""The planner and POST /api/plan with a fake Claude. Nothing leaves this computer."""

import asyncio
import json
import threading
from types import SimpleNamespace
from unittest import mock

import anthropic
import httpx
import pytest
from fastapi.testclient import TestClient

import planner as planner_module
from main import create_app
from planner import SCHEMA, SYSTEM, Planner
from runner import Runner

BAKE = {"program_id": 36, "celsius": 180, "minutes": 60}
SOUS_VIDE = {"program_id": 72, "celsius": 57, "minutes": 90}
GOOD = {"question": None, "title": "Chicken", "todo": ["Salt it."], "steps": [BAKE]}
ASKS = {"question": "How heavy?", "title": "Chicken", "todo": [], "steps": []}


def reply(plan, stop="end_turn"):
    text = plan if isinstance(plan, str) else json.dumps(plan)
    return SimpleNamespace(
        model="fake", stop_reason=stop,
        usage=SimpleNamespace(input_tokens=1, output_tokens=2),
        content=[SimpleNamespace(type="thinking"), SimpleNamespace(type="text", text=text)],
    )  # fmt: skip


class FakeClaude:
    def __init__(self, *replies):
        self.replies, self.calls = list(replies), []
        self.beta = SimpleNamespace(messages=self)

    async def create(self, **call):
        self.calls.append(call)
        answer = self.replies.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return await answer() if callable(answer) else answer


@pytest.fixture
def ask(tmp_path):
    """ask(claude, **body) posts to /api/plan. The oven must never be used."""
    clients = []

    def oven(_):
        raise AssertionError("the planner used the oven")

    def post(claude, request="chicken", **body):
        app = create_app(Runner(oven, tmp_path / "note.json"), Planner(claude))
        client = TestClient(app, base_url="http://localhost").__enter__()
        clients.append(client)
        body = {"request": request, "history": [], "steps": [], "unit": "F", **body}
        return client.post("/api/plan", json=body)

    yield post
    for client in clients:
        client.__exit__(None, None, None)


def status_error(kind, status, text="x"):
    request = httpx.Request("POST", "https://example.invalid")
    return kind(text, response=httpx.Response(status, request=request), body=None)


def test_steps(ask):
    claude = FakeClaude(reply(GOOD))
    answer = ask(claude)
    assert (answer.status_code, answer.json()) == (200, GOOD)
    call = claude.calls[0]
    assert call["model"] == "claude-opus-5-6"
    assert call["output_config"]["format"]["schema"] is SCHEMA


def test_question(ask):
    assert ask(FakeClaude(reply(ASKS))).json() == ASKS


def test_not_cooking_leaves_the_steps_empty(ask):
    assert ask(FakeClaude(reply({**GOOD, "steps": []}))).json()["steps"] == []


@pytest.mark.parametrize("bad", [
    {**GOOD, "steps": [{**BAKE, "celsius": 177}]},
    {**GOOD, "steps": [{**BAKE, "celsius": 300}]},
    {**GOOD, "steps": [{**BAKE, "minutes": 0}]},
    {**GOOD, "steps": [{**BAKE, "minutes": 100_000}]},
    {**GOOD, "steps": [{**BAKE, "program_id": 10}]},
    {**GOOD, "steps": [BAKE] * 21},
    {**GOOD, "steps": [SOUS_VIDE, BAKE]},
    {**ASKS, "steps": [BAKE]},
    {**GOOD, "todo": []},
    "{not json",
])  # fmt: skip
def test_unusable_plan_is_corrected_once(ask, bad):
    claude = FakeClaude(reply(bad), reply(GOOD))
    assert ask(claude).json() == GOOD
    assert "cannot do this" in claude.calls[1]["messages"][-1]["content"]
    assert ask(FakeClaude(reply(bad), reply(bad))).status_code == 502


@pytest.mark.parametrize("stop", ["max_tokens", "schema_enforcement_failed"])
def test_cut_off_answer_is_never_used(ask, stop):
    assert ask(FakeClaude(reply(GOOD, stop), reply(GOOD, stop))).status_code == 502
    assert ask(FakeClaude(reply("", stop), reply(GOOD))).json() == GOOD


def test_refusal(ask):
    answer = ask(FakeClaude(reply("", "refusal")))
    assert answer.status_code == 502 and "did not want" in answer.json()["detail"]


@pytest.mark.parametrize("error, words", [
    (status_error(anthropic.AuthenticationError, 401), "did not accept"),
    (status_error(anthropic.RateLimitError, 429), "Too many"),
    (status_error(anthropic.BadRequestError, 400, "Your credit balance is too low"), "no credit"),
    (status_error(anthropic.InternalServerError, 500), "a problem"),
    (anthropic.APIConnectionError(request=httpx.Request("POST", "https://x.invalid")), "reached"),
])  # fmt: skip
def test_errors_are_explained(ask, error, words):
    answer = ask(FakeClaude(error))
    assert answer.status_code == 502 and words in answer.json()["detail"]


def test_timeout(ask):
    config = planner_module.CONFIG.model_copy(update={"request_timeout_seconds": 0.05})
    with mock.patch.object(planner_module, "CONFIG", config):
        answer = ask(FakeClaude(lambda: asyncio.sleep(5)))
    assert answer.status_code == 502 and "too long" in answer.json()["detail"]


def test_without_a_key(ask, tmp_path):
    with mock.patch.object(planner_module, "secret", lambda _: ""):
        answer = ask(None)
        assert answer.status_code == 502 and "ANTHROPIC_API_KEY" in answer.json()["detail"]
        app = create_app(Runner(lambda _: None, tmp_path / "n.json"))
        form = TestClient(app, base_url="http://localhost").get("/api/programs").json()
        assert "ANTHROPIC_API_KEY" in form["planner_missing"]


def test_one_at_a_time_and_free_again_afterwards(tmp_path):
    entered, go = threading.Event(), threading.Event()

    async def slow():
        entered.set()
        while not go.is_set():
            await asyncio.sleep(0.01)
        return reply(GOOD)

    app = create_app(Runner(lambda _: None, tmp_path / "n.json"), Planner(FakeClaude(slow, reply(GOOD))))
    body = {"request": "x", "history": [], "steps": [], "unit": "C"}
    with TestClient(app, base_url="http://localhost") as client:
        first = []
        thread = threading.Thread(target=lambda: first.append(client.post("/api/plan", json=body)))
        thread.start()
        assert entered.wait(5)
        assert client.post("/api/plan", json=body).status_code == 409
        assert client.get("/api/status").status_code == 200  # the rest keeps working
        go.set()
        thread.join(5)
        assert first[0].status_code == 200
        assert client.post("/api/plan", json=body).status_code == 200


def test_the_conversation_and_the_form_are_sent(ask):
    claude = FakeClaude(reply(GOOD))
    history = [{"request": f"r{i}", "plan": ASKS} for i in range(15)]
    ask(claude, "1.6 kg", history=history, steps=[BAKE], unit="C")
    messages = claude.calls[0]["messages"]
    assert len(messages) == 21 and messages[0]["content"] == "r5"
    assert [m["role"] for m in messages[-3:]] == ["user", "assistant", "user"]
    assert "1.6 kg" in messages[-1]["content"] and '"celsius": 180' in messages[-1]["content"]
    assert "°C" in messages[-1]["content"]


@pytest.mark.parametrize("chosen, words", [
    ("frozen", "The food is: frozen"), ("fridge", "from the fridge"),
    ("room", "at room temperature"), (None, "not chosen"),
])  # fmt: skip
def test_where_the_food_comes_from_is_sent(ask, chosen, words):
    claude = FakeClaude(reply(GOOD))
    assert ask(claude, food_from=chosen).status_code == 200
    assert words in claude.calls[0]["messages"][-1]["content"]


def test_limits(ask):
    assert ask(FakeClaude(), food_from="cellar").status_code == 422
    assert ask(FakeClaude(), "x" * 1001).status_code == 422
    assert ask(FakeClaude(), "").status_code == 422


def test_the_text_is_not_logged(ask, caplog):
    caplog.set_level("DEBUG")
    ask(FakeClaude(reply({**GOOD, "title": "secret-title"})), "secret-request")
    ask(FakeClaude(status_error(anthropic.BadRequestError, 400, "secret-error")), "secret-request")
    ours = [r.getMessage() for r in caplog.records]
    assert ours and not any("secret-" in line for line in ours)


def test_the_prompt_lists_every_program():
    for program in planner_module.PROGRAMS.values():
        assert f"- {program['program_id']}: {program['name']}" in SYSTEM


def test_cooking_times_are_read_for_every_question(ask, tmp_path, monkeypatch):
    times = tmp_path / "times.md"
    monkeypatch.setattr(planner_module, "TIMES_FILE", times)
    claude = FakeClaude(*[reply(GOOD)] * 3)
    times.write_text("- Broccoli {florets} 1–4", encoding="utf-8")
    ask(claude)
    times.write_text("- Broccoli 9", encoding="utf-8")
    ask(claude)
    times.unlink()
    assert ask(claude).status_code == 200  # it still plans, from what Claude knows
    first, second, third = (call["system"] for call in claude.calls)
    assert first.startswith(SYSTEM) and "- Broccoli {florets} 1–4" in first
    assert "- Broccoli 9" in second and "florets" not in second
    assert third == SYSTEM


def test_the_shipped_cooking_times_are_sent(ask):
    claude = FakeClaude(reply(GOOD))
    ask(claude)
    system = claude.calls[0]["system"]
    assert "## My own notes" in system and "Beef sirloin 2.5 cm: 56 °C 120" in system
