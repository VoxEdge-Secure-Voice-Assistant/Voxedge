"""Tests for GENERAL_QUERY intent routing and KnowledgeService (Ollama + live lookup)."""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

backend_dir = Path(__file__).resolve().parent.parent
if str(backend_dir) not in sys.path:
    sys.path.insert(0, str(backend_dir))

from app.database.session import Base
from app.models.device import Device
from app.services.context_service import ContextService
from app.services.decision_engine import DecisionEngine
from app.services.intent_service import (
    CONTROL_DEVICE,
    EMERGENCY,
    GENERAL_QUERY,
    HELP,
    STATUS_CHECK,
    UNKNOWN,
    IntentService,
)
from app.services.knowledge_service import KnowledgeService


@pytest.fixture
def db_session():
    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine)
    session = Session()
    session.add_all([
        Device(id="bedroom_light", name="Bedroom Light", device_type="light", location="bedroom", state="OFF", supported_actions='["ON", "OFF"]'),
        Device(id="living_room_light", name="Living Room Light", device_type="light", location="living_room", state="OFF", supported_actions='["ON", "OFF"]'),
        Device(id="fan", name="Fan", device_type="fan", location="bedroom", state="OFF", supported_actions='["ON", "OFF"]'),
    ])
    session.commit()
    yield session
    session.close()


def test_intent_routing_preserves_existing_commands():
    svc = IntentService()
    assert svc.extract("turn on the fan").intent == CONTROL_DEVICE
    assert svc.extract("is the fan on").intent == STATUS_CHECK
    assert svc.extract("what can you do").intent == HELP
    assert svc.extract("I can't breathe").intent == EMERGENCY
    assert svc.extract("blah blah random words").intent == UNKNOWN
    assert svc.extract("xyzzy plugh").intent == UNKNOWN


@pytest.mark.parametrize(
    "query",
    [
        "What is the weather in Mumbai today?",
        "What are the symptoms of dehydration",
        "Is paracetamol safe to take on an empty stomach?",
        "Tell me today's latest news",
        "Who is the prime minister of India",
        "Is it going to rain today",
    ],
)
def test_intent_routes_questions_to_general_query(query: str):
    svc = IntentService()
    res = svc.extract(query)
    assert res.intent == GENERAL_QUERY


def test_knowledge_service_ollama_medical_disclaimer():
    ks = KnowledgeService()
    with patch.object(ks, "_fetch_live_context", return_value=("", "")), \
         patch.object(ks, "_resolve_ollama_model", return_value="qwen2.5:1.5b"), \
         patch.object(ks, "_query_ollama", return_value="Drink plenty of water and oral rehydration fluids."):
        ans = ks.answer_query("What should I do for mild dehydration?")
        assert ans.source == "ollama"
        assert ans.is_medical is True
        assert "consult a doctor" in ans.answer.lower()


def test_knowledge_service_weather_fallback_when_ollama_offline():
    ks = KnowledgeService()
    with patch.object(ks, "_fetch_live_context", return_value=("Current weather in Mumbai, India: Clear sky, 29°C.", "weather data")), \
         patch.object(ks, "_resolve_ollama_model", return_value=None):
        ans = ks.answer_query("What is the weather in Mumbai?")
        assert ans.source == "web_fallback"
        assert ans.live_context_used is True
        assert "29°C" in ans.answer


def test_decision_engine_executes_general_query(db_session):
    svc = IntentService()
    ctx = ContextService()
    engine = DecisionEngine(db=db_session, context=ctx)

    mock_answer = MagicMock(
        answer="Current weather in Delhi is 24°C and clear.",
        source="ollama+web",
        model_used="qwen2.5:1.5b",
        live_context_used=True,
        is_medical=False,
        reason="Answered locally by Ollama (qwen2.5:1.5b) with live weather data.",
    )
    with patch.object(engine.knowledge_service, "answer_query", return_value=mock_answer):
        ir = svc.extract("What is the weather in Delhi today")
        dec = engine.decide(ir, "qa-session-1")

    assert dec.outcome == "EXECUTE"
    assert dec.intent == GENERAL_QUERY
    assert "24°C" in dec.message
    assert dec.entities["qa_source"] == "ollama+web"


def test_multi_turn_qa_passes_conversation_history(db_session):
    svc = IntentService()
    ctx = ContextService()
    engine = DecisionEngine(db=db_session, context=ctx)

    captured_histories = []

    def fake_answer(query, conversation_history=None):
        captured_histories.append(list(conversation_history or []))
        return MagicMock(
            answer="Diabetes affects blood sugar levels.",
            source="ollama",
            model_used="qwen2.5:1.5b",
            live_context_used=False,
            is_medical=True,
            reason="Answered locally.",
        )

    with patch.object(engine.knowledge_service, "answer_query", side_effect=fake_answer):
        engine.decide(svc.extract("What is diabetes?"), "qa-conv-1")
        dec2 = engine.decide(svc.extract("How can I prevent it?"), "qa-conv-1")

    assert len(captured_histories) == 2
    assert captured_histories[0] == []
    assert len(captured_histories[1]) == 2
    assert captured_histories[1][0]["role"] == "user"
    assert captured_histories[1][1]["role"] == "assistant"
    assert dec2.entities["history_turns_used"] == 1
