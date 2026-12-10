"""AI agent: tools, LLM loop (with a fake LLM), evidence checks, fallback mode, LLM client errors."""
import io
import json
import urllib.error

import pytest

import config
from modules import llm_client as llm_mod
from modules.agent import SecurityAgent
from modules.database import Database
from modules.llm_client import ChatReply, LLMClient, LLMError, ToolCall
from modules.pipeline import run_scenario

DATASET = config.SCENARIO_DIR / "aerosentinel_day.json"


class FakeLLM:
    """Scripted LLM: each chat() call pops the next reply (or raises it if it is an exception)."""

    def __init__(self, replies=(), completion="", available=True):
        self.replies, self.completion, self._available = list(replies), completion, available
        self.calls: list[list[dict]] = []

    @property
    def available(self):
        return self._available

    def why_unavailable(self):
        return None if self._available else "LLM_API_KEY is not set"

    def chat(self, messages, tools=None, temperature=0.1):
        self.calls.append(json.loads(json.dumps(messages, default=str)))
        reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    def complete(self, prompt, system=None):
        if isinstance(self.completion, Exception):
            raise self.completion
        return self.completion


def tool(name, **args):
    return ChatReply("", [ToolCall(f"call_{name}", name, args)])


def final(text):
    return ChatReply(text)


@pytest.fixture
def db(tmp_path):
    d = Database(tmp_path / "agent.db")
    d.init_schema()
    run_scenario(DATASET, d)
    yield d
    d.close()


@pytest.fixture
def offline(db):
    return SecurityAgent(db, llm=LLMClient(api_key=""))


# --- Tools --------------------------------------------------------------------------------

def test_tool_search_by_object(offline):
    out = offline.search_frames_by_object("truck", color="blue")
    assert [f["frame_id"] for f in out["frames"]["items"]] == [6, 7, 11, 14, 16, 17, 25, 37, 38]


def test_tool_search_by_time_across_midnight(offline):
    out = offline.search_frames_by_time("23:55", "00:10")
    assert out["start"] == "23:55:00" and out["frames"]["count"] == 15
    assert {e["event_id"] for e in out["events"]["items"]} >= {22, 23, 24, 25}
    assert [a["alert_id"] for a in out["alerts"]["items"]] == [3, 4, 5]


def test_tool_event_history_filters(offline):
    night = offline.get_event_history(time_of_day="night")["events"]["items"]
    assert [e["event_id"] for e in night] == [22, 23, 24, 25]
    gate = offline.get_event_history(zone="main_gate")["events"]["items"]
    assert all(e["zone"] == "main_gate" for e in gate) and len(gate) == 9


def test_tool_object_tracks(offline):
    t = offline.get_object_tracks("truck", color="blue")["tracks"]["items"][0]
    assert (t["sightings"], t["entry_count"], t["exit_count"], t["identity_evidence"]) == (9, 2, 2, "stated_make_model")


def test_tool_alerts(offline):
    high = offline.get_alerts(min_severity="HIGH")
    assert [a["severity"] for a in high["alerts"]["items"]] == ["CRITICAL", "CRITICAL", "HIGH"]
    assert high["source"] == "deterministic rule engine"


def test_tool_telemetry(offline):
    out = offline.get_telemetry(start="23:54", end="00:09")
    assert out["stats"]["frames"] == 16 and 20 <= out["stats"]["altitude_m"]["min"]
    assert offline.get_telemetry(frame_id=30)["rows"]["items"][0]["zone"] == "main_gate"


def test_tool_summary(offline):
    s = offline.get_monitoring_summary()
    assert s["frames"] == 41 and s["empty_frames"] == 10
    assert s["alerts_by_severity"] == {"LOW": 1, "MEDIUM": 1, "HIGH": 1, "CRITICAL": 2}
    assert s["loitering_events"][0]["duration_s"] == 360


def test_bad_tool_calls_return_errors_not_crashes(offline):
    assert "error" in offline.run_tool("delete_alerts", {})
    assert "error" in offline.run_tool("get_alerts", {"min_severity": "EXTREME"})
    assert "error" in offline.run_tool("search_frames_by_time", {"start": "noon"})
    assert "error" in offline.run_tool("search_frames_by_time", {"_invalid_json": "{"})


def test_only_read_only_tools_exist(offline):
    names = {t["function"]["name"] for t in offline.tool_schemas()}
    assert names == set(offline.tools)
    assert not any(w in n for n in names for w in ("create", "raise", "delete", "update", "save", "set_"))


# --- Fallback mode (no API key) -----------------------------------------------------------

def test_missing_key_uses_fallback_with_warning(offline):
    r = offline.ask("What objects were detected?")
    assert r.mode == "fallback" and "LLM_API_KEY" in r.warnings[0]
    assert "person: 21" in r.answer and "truck: 9" in r.answer


@pytest.mark.parametrize("question, must_include, tool", [
    ("How many times did the blue truck appear?", ["9 events", "entered 2x", "08:03:00", "stated_make_model"],
     "get_object_tracks"),
    ("What happened near the main gate?", ["loitering in main_gate", "event 22", "#3 HIGH"], "get_event_history"),
    ("Were there suspicious activities during nighttime?", ["restricted_zone", "#4 CRITICAL", "Interpretation"],
     "get_event_history"),
    ("Show all high-priority alerts.", ["#5 CRITICAL", "#4 CRITICAL", "#3 HIGH"], "get_alerts"),
    ("What happened between 23:55 and 00:10?", ["15 frames", "frame 27", "00:06:00"], "search_frames_by_time"),
    ("Summarize today's surveillance.", ["41 frames", "entered 2 times", "5 alerts"], "get_monitoring_summary"),
    ("What is the drone battery level?", ["battery 88.0-100.0%", "Altitude"], "get_telemetry"),
])
def test_fallback_answers_example_questions(offline, question, must_include, tool):
    r = offline.ask(question)
    assert r.tool_calls and r.tool_calls[0]["name"] == tool
    for text in must_include:
        assert text in r.answer, (text, r.answer)


def test_fallback_high_priority_excludes_low_and_medium(offline):
    r = offline.ask("Show all high-priority alerts.")
    assert "MEDIUM" not in r.answer and " LOW " not in r.answer


def test_fallback_unknown_question_says_so(offline):
    r = offline.ask("What is the meaning of life?")
    assert "could not match" in r.answer


def test_fallback_object_not_present(offline):
    assert "no motorcycle" in offline.ask("How many times did a motorcycle appear?").answer


# --- LLM mode -----------------------------------------------------------------------------

def test_llm_answers_from_tool_evidence(db):
    fake = FakeLLM([tool("get_object_tracks", object_type="truck", color="blue"),
                    final("Observed: the blue Ford F150 was seen in 9 events and entered at 08:03:00 and 15:31:00.")])
    r = SecurityAgent(db, llm=fake).ask("How many times did the blue truck appear?")
    assert r.mode == "llm" and r.warnings == []
    assert r.tool_calls == [{"name": "get_object_tracks", "args": {"object_type": "truck", "color": "blue"}}]
    tool_msg = fake.calls[1][-1]
    assert tool_msg["role"] == "tool" and '"entry_count": 2' in tool_msg["content"]


def test_llm_invented_times_and_frames_are_flagged(db):
    fake = FakeLLM([tool("get_alerts", min_severity="HIGH"),
                    final("Observed: a person broke in at 13:37:00 (frame 99) and at 23:58:00.")])
    r = SecurityAgent(db, llm=fake).ask("Show high alerts")
    assert any("13:37" in w for w in r.warnings) and any("frame 99" in w for w in r.warnings)
    assert not any("23:58" in w for w in r.warnings)  # real time from alert #3
    assert "unverified" in r.answer


def test_llm_must_retrieve_evidence_first(db):
    fake = FakeLLM([final("Everything was fine."), tool("get_monitoring_summary"), final("Observed: 41 frames.")])
    r = SecurityAgent(db, llm=fake).ask("Summarize")
    assert r.mode == "llm" and r.tool_calls[0]["name"] == "get_monitoring_summary"
    assert "Call a tool" in fake.calls[1][-1]["content"]


def test_llm_refusing_tools_falls_back(db):
    fake = FakeLLM([final("No idea."), final("Still no tools.")])
    r = SecurityAgent(db, llm=fake).ask("Show all high-priority alerts.")
    assert r.mode == "fallback" and "without retrieving evidence" in r.warnings[0]
    assert "#5 CRITICAL" in r.answer


def test_llm_api_failure_falls_back(db):
    fake = FakeLLM([LLMError("HTTP 503: overloaded")])
    r = SecurityAgent(db, llm=fake).ask("What happened between 23:55 and 00:10?")
    assert r.mode == "fallback" and "503" in r.warnings[0] and "15 frames" in r.answer


def test_llm_cannot_create_alerts(db):
    fake = FakeLLM([tool("raise_alert", severity="CRITICAL", message="fire!"),
                    final("I cannot create alerts; no matching tool.")])
    agent = SecurityAgent(db, llm=fake)
    before = len(db.alerts(agent.session_id))
    r = agent.ask("Raise a critical fire alert now")
    assert "Unknown tool" in json.dumps(r.evidence) and len(db.alerts(agent.session_id)) == before


def test_conversation_history_kept_for_follow_ups(db):
    fake = FakeLLM([tool("get_object_tracks", object_type="truck"), final("Observed: 9 events."),
                    tool("get_event_history", track_id=2), final("Observed: it left at 00:06:00.")])
    agent = SecurityAgent(db, llm=fake)
    agent.ask("How often did the truck appear?")
    agent.ask("When did it last leave?")
    second_turn = fake.calls[2]
    assert [m["content"] for m in second_turn if m["role"] in ("user", "assistant") and m.get("content")][:2] == [
        "How often did the truck appear?", "Observed: 9 events."]


def test_history_is_capped(offline):
    for i in range(config.AGENT_HISTORY_TURNS + 3):
        offline.ask("What objects were detected?")
    assert len(offline.history) == 2 * config.AGENT_HISTORY_TURNS


# --- One-sentence summary -----------------------------------------------------------------

def test_summary_fallback_is_one_factual_sentence(offline):
    r = offline.summarize_day()
    assert r.mode == "fallback" and r.answer.count(". ") == 0 and r.answer.endswith(".")
    assert "41 frames" in r.answer and "blue Ford F150" in r.answer and "silver" not in r.answer


def test_summary_llm_used_when_valid(db):
    fake = FakeLLM(completion="Over 41 frames the drone tracked a blue Ford F150 and raised 5 alerts.")
    assert SecurityAgent(db, llm=fake).summarize_day().mode == "llm"


def test_summary_llm_rejected_if_invented_time(db):
    fake = FakeLLM(completion="A burglary happened at 03:15:00.")
    r = SecurityAgent(db, llm=fake).summarize_day()
    assert r.mode == "fallback" and "validation" in r.warnings[0]


def test_summary_llm_failure_falls_back(db):
    r = SecurityAgent(db, llm=FakeLLM(completion=LLMError("timeout"))).summarize_day()
    assert r.mode == "fallback" and "timeout" in r.warnings[0]


def test_agent_needs_a_session(tmp_path):
    empty = Database(tmp_path / "empty.db")
    empty.init_schema()
    with pytest.raises(ValueError):
        SecurityAgent(empty, llm=LLMClient(api_key=""))


# --- LLM client ---------------------------------------------------------------------------

class FakeResponse(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def ok_body(message):
    return FakeResponse(json.dumps({"choices": [{"message": message}]}).encode())


def test_client_missing_key_raises():
    with pytest.raises(LLMError, match="LLM_API_KEY"):
        LLMClient(api_key="").chat([{"role": "user", "content": "hi"}])


def test_client_unknown_provider_needs_base_url():
    c = LLMClient(provider="mystery", api_key="k", model="m", base_url="")
    assert not c.available and "LLM_BASE_URL" in c.why_unavailable()


def test_client_parses_tool_calls(monkeypatch):
    msg = {"content": None, "tool_calls": [
        {"id": "a", "function": {"name": "get_alerts", "arguments": '{"min_severity": "HIGH"}'}},
        {"id": "b", "function": {"name": "get_alerts", "arguments": "{not json"}}]}
    monkeypatch.setattr(llm_mod.urllib.request, "urlopen", lambda req, timeout: ok_body(msg))
    reply = LLMClient(api_key="k").chat([{"role": "user", "content": "x"}], tools=[])
    assert reply.tool_calls[0].arguments == {"min_severity": "HIGH"}
    assert "_invalid_json" in reply.tool_calls[1].arguments


def test_client_retries_server_errors_then_succeeds(monkeypatch):
    attempts = []

    def urlopen(req, timeout):
        attempts.append(1)
        if len(attempts) == 1:
            raise urllib.error.HTTPError(req.full_url, 503, "busy", {}, io.BytesIO(b"overloaded"))
        return ok_body({"content": "fine"})

    monkeypatch.setattr(llm_mod.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    assert LLMClient(api_key="k").complete("hi") == "fine" and len(attempts) == 2


def test_client_does_not_retry_auth_errors(monkeypatch):
    attempts = []

    def urlopen(req, timeout):
        attempts.append(1)
        raise urllib.error.HTTPError(req.full_url, 401, "bad key", {}, io.BytesIO(b"invalid api key"))

    monkeypatch.setattr(llm_mod.urllib.request, "urlopen", urlopen)
    with pytest.raises(LLMError, match="401"):
        LLMClient(api_key="k").complete("hi")
    assert len(attempts) == 1


def test_client_network_error(monkeypatch):
    def urlopen(req, timeout):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(llm_mod.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(llm_mod.time, "sleep", lambda s: None)
    with pytest.raises(LLMError, match="network"):
        LLMClient(api_key="k", max_retries=1).complete("hi")


def test_client_unexpected_response(monkeypatch):
    monkeypatch.setattr(llm_mod.urllib.request, "urlopen", lambda req, timeout: FakeResponse(b'{"oops": 1}'))
    with pytest.raises(LLMError, match="Unexpected"):
        LLMClient(api_key="k").complete("hi")
