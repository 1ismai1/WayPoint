"""Tier 2/3 fill: the model picks answers, Playwright applies them; agents are loop-guarded."""

import asyncio
import logging

import pytest

from app.services.auto_apply.llm_fill import pick_answers, validate
from app.services.auto_apply.tier2_browser_use import Tier2Result, _run_guarded

FIELDS = [
    {"field_type": "radio", "question": "Are you willing to relocate?", "options": ["Yes", "No"], "name": "r"},
    {"field_type": "radio", "question": "Major?", "options": ["Electrical Engineering - EE", "Business"], "name": "m"},
    {"field_type": "text", "label": "Relocation city", "id": "city"},
    {"field_type": "file", "label": "Resume"},
]


def test_validate_keeps_only_real_options_and_short_text():
    raw = {"answers": [
        {"i": 0, "answer": "yes"},
        {"i": 1, "answer": "Mechanical"},          # not an option: dropped
        {"i": 2, "answer": "Waterloo, ON"},
        {"i": 3, "answer": "resume.pdf"},          # files never come from the model
        {"i": 9, "answer": "x"},                   # out of range
    ]}
    assert validate(FIELDS, raw) == {0: "Yes", 2: "Waterloo, ON"}


def test_pick_answers_survives_model_errors():
    class Boom:
        async def chat_json(self, **kw):
            raise RuntimeError("ollama down")

    assert asyncio.run(pick_answers(Boom(), "m", FIELDS, {}, {}, [])) == {}


def test_prompt_never_carries_secrets():
    seen = {}

    class Spy:
        async def chat_json(self, prompt, system, model, schema_hint):
            seen["prompt"] = prompt
            return {"answers": [{"i": 0, "answer": "Yes"}]}

    out = asyncio.run(pick_answers(Spy(), "m", FIELDS, {"email": "a@b.c", "password": "hunter2"}, {}, []))
    assert out == {0: "Yes"}
    assert "hunter2" not in seen["prompt"]


@pytest.mark.asyncio
async def test_agent_stopped_when_it_repeats_the_same_step():
    class Looper:
        async def run(self, max_steps=15):
            log = logging.getLogger("browser_use.agent.loop")
            for n in range(1, 50):
                log.info("step %s: import ast", n)
                await asyncio.sleep(0.01)
            return "never"

    res = await _run_guarded(Looper(), 25, timeout_s=10)
    assert isinstance(res, Tier2Result) and not res.completed
    assert "repeated" in res.summary


@pytest.mark.asyncio
async def test_agent_stopped_after_time_limit():
    class Slow:
        async def run(self, max_steps=15):
            await asyncio.sleep(5)

    res = await _run_guarded(Slow(), 5, timeout_s=0.2)
    assert isinstance(res, Tier2Result) and "Stopped after" in res.summary
