"""Training-data logging for the future field-answer and grading fine-tunes."""

from __future__ import annotations

import json
from types import SimpleNamespace

from app.services import training_data as td
from app.services.gatekeeper import GatekeeperResult


def _field(label, kind="text", **kw):
    return {"label": label, "field_type": kind, **kw}


def test_fill_then_final_marks_corrections_and_weights():
    td.set_current_job(7, "workday", "acme.wd3.myworkdayjobs.com")
    td.log_field(_field("First Name"), "Alex", tier=1, source="profile")
    td.log_field(
        _field("Field of Study", "dropdown"), "Applied Electronics", tier=2, source="llm",
        options=["Applied Electronics", "Computer Engineering"], model="qwen3:8b",
    )
    td.log_field(_field("Password", "password"), "secret", tier=1, source="profile")  # never logged
    counts = td.log_final_answers(7, [
        {"label": "First Name", "answer": "Alex"},
        {"label": "Field of Study", "answer": "Computer Engineering"},
        {"label": "Pronouns", "answer": "they/them"},
    ])
    assert counts == {"confirmed": 1, "corrected": 1, "human_only": 1}

    rows = td.read_jsonl("fields.jsonl")
    assert not any("secret" in json.dumps(r) for r in rows)

    ex = {e["label"]: e for e in td.field_examples()}
    assert ex["Field of Study"]["answer"] == "Computer Engineering"
    assert ex["Field of Study"]["status"] == "corrected"
    assert ex["Field of Study"]["weight"] == td.USER_WEIGHT
    assert ex["Field of Study"]["options"] == ["Applied Electronics", "Computer Engineering"]
    assert ex["First Name"]["weight"] == 2
    assert ex["Pronouns"]["status"] == "human_only"


def _result(score, rubric=True):
    return GatekeeperResult(
        decision="READY_FOR_REVIEW", fit_score=score,
        rubric=[{"section": "A", "score": 4}] if rubric else [],
        raw_model_output={"fit_score": score, "rubric": [{"section": "A", "score": 4}]},
    )


def test_grades_keep_gemini_only_and_user_grade_wins():
    td.log_grade(1, "Firmware Intern", "Acme", "Write C for STM32.", _result(80), "gemini:flash-lite")
    td.log_grade(2, "Sales Intern", "Beta", "Sell things.", _result(85), "local:qwen3:8b")
    td.log_grade(3, "Rule reject", "Gamma", "12-month term.", _result(0, rubric=False), "gemini:x")
    jobs = [SimpleNamespace(
        id=1, title="Firmware Intern", company="Acme", description="Write C for STM32.",
        fit_score=80, user_fit_score=92, user_grade_note="Exact match", dealbreaker_reason=None,
    )]
    grades = td.grade_examples(jobs)
    assert [g["job_id"] for g in grades] == [1]
    assert grades[0]["target_score"] == 92 and grades[0]["weight"] == td.USER_WEIGHT

    st = td.status(jobs)
    assert st["grades"]["examples"] == 1 and st["grades"]["your_grades"] == 1
    assert st["fields"]["goal"] == 1000 and st["grades"]["goal"] == 400


def test_export_writes_drop_in_chat_rows(tmp_path):
    td.set_current_job(9, "greenhouse", "boards.greenhouse.io")
    td.log_field(_field("Are you enrolled?", "radio"), "Yes", tier=1, source="rules", options=["Yes", "No"])
    td.log_final_answers(9, [{"label": "Are you enrolled?", "answer": "No"}])
    td.log_grade(1, "Firmware Intern", "Acme", "Write C.", _result(75), "gemini:flash-lite")

    out = td.export([], {"school": "Example U"}, out_dir=tmp_path)
    assert out["fields"] == 1 and out["fields_chat_rows"] == td.USER_WEIGHT
    row = json.loads((tmp_path / "fields_chat.jsonl").read_text().splitlines()[0])
    roles = [m["role"] for m in row["messages"]]
    assert roles == ["system", "user", "assistant"]
    assert json.loads(row["messages"][2]["content"]) == {"answers": [{"i": 0, "answer": "No"}]}
    assert "Example U" in row["messages"][1]["content"]

    grade = json.loads((tmp_path / "grades_chat.jsonl").read_text().splitlines()[0])
    assert json.loads(grade["messages"][2]["content"])["fit_score"] == 75
    assert "Write C." in grade["messages"][1]["content"]



def test_unticked_checkbox_is_a_correction_only_if_waypoint_ticked_it():
    from app.services.auto_apply.tier1.interventions import answered_field

    box = {"label": "Send me job alerts", "field_type": "checkbox", "checked": False}
    assert answered_field(box)["answer"] == "No"
    td.set_current_job(11, "workday", "x.myworkdayjobs.com")
    td.log_field({"label": "I agree to the terms", "field_type": "checkbox"}, "Yes", tier=1, source="profile")
    counts = td.log_final_answers(11, [
        {"label": "I agree to the terms", "field_type": "checkbox", "answer": "No"},
        {"label": "Send me job alerts", "field_type": "checkbox", "answer": "No"},
    ])
    assert counts == {"confirmed": 0, "corrected": 1, "human_only": 0}


def test_workday_chip_box_reads_the_picked_chips():
    import asyncio

    from playwright.async_api import async_playwright

    from app.services.auto_apply.edit_watcher import read_snapshot

    html = """
    <label for="src">How Did You Hear About Us?</label>
    <div data-automation-id="multiSelectContainer">
      <div data-automation-id="selectedItem">Job Board</div>
      <input id="src" data-automation-id="searchBox" value="">
    </div>
    <label for="t"><input id="t" type="checkbox"> I agree</label>"""

    async def run():
        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page()
            await page.set_content(html)
            snap = await read_snapshot(page)
            await browser.close()
            return snap

    snap = asyncio.run(run())
    answers = {v["label"]: v["answer"] for v in snap.values()}
    assert answers.get("How Did You Hear About Us?") == "Job Board"
    assert answers.get("I agree") == "No"


def test_glyphs_screen_reader_text_and_star_labels():
    from app.services.auto_apply.tier1.interventions import answered_field

    assert td.is_noise_answer("") and td.is_noise_answer("One or more results available.")
    assert not td.is_noise_answer("CAN (+1)")
    assert answered_field({"label": "Degree", "field_type": "dropdown", "value": ""}) is None
    td.set_current_job(12, "successfactors", "jobs.example.com")
    td.log_field({"label": "* Primary Phone", "field_type": "text"}, "5550109999", tier=1, source="profile")
    counts = td.log_final_answers(12, [{"label": "Primary Phone:", "answer": "5550109999"}])
    assert counts["confirmed"] == 1
    td.log_final_answers(12, [{"label": "Type of Business", "answer": ""}])  # old junk row
    assert "Type of Business" not in {e["label"] for e in td.field_examples()}
