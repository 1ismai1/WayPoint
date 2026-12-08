import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest

from app.config import Settings
from app.services.ats_detector import ATSType, detect_ats
from app.services.gatekeeper import Gatekeeper, GatekeeperResult
from app.services.llm_client import OllamaClient
from app.services.profile_store import CandidateProfile, ProfileStore
from app.services.url_utils import unwrap_and_canonicalize


def _make_profile_store(tmp_path: Path) -> ProfileStore:
    profile_path = tmp_path / "profile.local.json"
    example_path = tmp_path / "profile.example.json"
    resumes_dir = tmp_path / "resumes"
    resumes_dir.mkdir(parents=True, exist_ok=True)
    store = ProfileStore(
        profile_path=profile_path,
        example_path=example_path,
        resumes_dir=resumes_dir,
    )
    store.save(CandidateProfile())
    return store


@pytest.mark.asyncio
async def test_unwrap_url_handles_redirect_chain_and_invalid_schemes(
    monkeypatch: pytest.MonkeyPatch,
):
    # 1. Invalid schemes must raise ValueError immediately
    with pytest.raises(ValueError):
        await unwrap_and_canonicalize("javascript:alert(1)")

    with pytest.raises(ValueError):
        await unwrap_and_canonicalize("file:///etc/passwd")

    with pytest.raises(ValueError):
        await unwrap_and_canonicalize("not-a-url")

    # 2. HTTP 302 redirect chain + tracking parameter stripping
    target_workday_url = (
        "https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/"
        "job/Santa-Clara/Firmware-Intern_JR1234"
        "?utm_source=linkedin&utm_medium=social&gh_src=abc123&ref=jobboard&fbclid=fb999&gh_jid=42"
    )
    js_stub_url = "https://tracker.example.com/js-redirect"
    meta_stub_url = "https://tracker.example.com/meta-redirect"

    seen_requests: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url_str = str(request.url)
        seen_requests.append(url_str)
        if url_str == "https://short.example.com/nv?utm_source=newsletter&ref=partner_token":
            return httpx.Response(
                302,
                headers={"Location": "https://mid.example.com/hop?utm_campaign=fall"},
            )
        if url_str.startswith("https://short.example.com/nv"):
            return httpx.Response(404)
        if url_str.startswith("https://mid.example.com/hop"):
            return httpx.Response(302, headers={"Location": target_workday_url})
        if url_str.startswith("https://nvidia.wd5.myworkdayjobs.com/"):
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text="<html><body><h1>Firmware Intern</h1><p>Apply now at NVIDIA.</p></body></html>",
            )
        if url_str == js_stub_url:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text='<html><script>window.location.replace("https://rivian.wd1.myworkdayjobs.com/job/1?utm_source=x");</script></html>',
            )
        if url_str == meta_stub_url:
            return httpx.Response(
                200,
                headers={"Content-Type": "text/html"},
                text='<html><head><meta http-equiv="refresh" content="0;url=https://jobs.lever.co/acme/123"></head></html>',
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def patched_async_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", patched_async_client)

    resolved = await unwrap_and_canonicalize(
        "https://short.example.com/nv?utm_source=newsletter&ref=partner_token"
    )
    assert seen_requests[0] == "https://short.example.com/nv?utm_source=newsletter&ref=partner_token"
    assert resolved == (
        "https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/"
        "job/Santa-Clara/Firmware-Intern_JR1234?gh_jid=42"
    )

    # 3. JS-redirect stub triggers playwright_fallback and canonicalizes output
    fallback_js = AsyncMock(
        return_value="https://rivian.wd1.myworkdayjobs.com/en-US/Rivian/job/1?utm_source=js&fbclid=111"
    )
    resolved_js = await unwrap_and_canonicalize(js_stub_url, playwright_fallback=fallback_js)
    fallback_js.assert_awaited_once_with(js_stub_url)
    assert resolved_js == "https://rivian.wd1.myworkdayjobs.com/en-US/Rivian/job/1"

    # 4. <meta http-equiv="refresh"> stub triggers playwright_fallback
    fallback_meta = AsyncMock(
        return_value="https://jobs.lever.co/acme/123?gh_src=meta&ref=portal"
    )
    resolved_meta = await unwrap_and_canonicalize(
        meta_stub_url, playwright_fallback=fallback_meta
    )
    fallback_meta.assert_awaited_once_with(meta_stub_url)
    assert resolved_meta == "https://jobs.lever.co/acme/123"


def test_detect_ats_covers_workday_tenants_icims_tesla_and_standard_boards():
    cases: list[tuple[str, ATSType]] = [
        (
            "https://nvidia.wd5.myworkdayjobs.com/en-US/NVIDIAExternalCareerSite/job/Firmware-Intern_JR1234",
            "workday",
        ),
        (
            "https://rivian.wd1.myworkdayjobs.com/careers/job/Embedded-Intern_R1",
            "workday",
        ),
        ("https://careers.amd.com/jobs/12345", "amd_icims"),
        ("https://jobs.icims.com/jobs/9876/firmware-co-op/job", "amd_icims"),
        ("https://www.tesla.com/careers/search/job/firmware-intern-123", "tesla_custom"),
        ("https://tesla.com/careers/search/job/embedded-intern-456", "tesla_custom"),
        ("https://boards.greenhouse.io/tenstorrent/jobs/123456", "greenhouse"),
        ("https://job-boards.greenhouse.io/anduril_alt/jobs/654321", "greenhouse"),
        ("https://jobs.lever.co/zoox/11111111-2222-3333-4444-555555555555", "lever"),
        ("https://jobs.ashbyhq.com/figure/aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee", "ashby"),
        ("https://careers.unknowncompany.com/openings/42", "generic"),
    ]
    for url, expected in cases:
        assert detect_ats(url) == expected, f"Failed ATS detection for {url}"


@pytest.mark.asyncio
async def test_ollama_client_rejects_non_local_urls_and_uses_no_cloud_keys(
    monkeypatch: pytest.MonkeyPatch,
):
    for bad_url in (
        "https://api.openai.com/v1",
        "https://api.anthropic.com",
        "http://192.168.1.25:11434",
    ):
        bad_settings = Settings.model_construct(ollama_base_url=bad_url)
        with pytest.raises(ValueError, match="loopback"):
            OllamaClient(bad_settings)

    captured_requests: list[tuple[httpx.Request, dict]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        captured_requests.append((request, body))
        return httpx.Response(
            200,
            json={
                "message": {
                    "role": "assistant",
                    "content": '<think>reasoning</think>\n```json\n{"ok": true, "score": 88}\n```',
                }
            },
        )

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def patched_async_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", patched_async_client)

    settings = Settings(_env_file=None)
    client = OllamaClient(settings)
    result = await client.chat_json(
        prompt="Score this role.",
        system="Return JSON only.",
    )

    assert result == {"ok": True, "score": 88}
    assert len(captured_requests) == 1
    req, payload = captured_requests[0]
    assert req.url.host in {"localhost", "127.0.0.1"}
    assert req.url.path == "/api/chat"
    assert "authorization" not in {k.lower() for k in req.headers.keys()}
    assert payload["model"] == "qwen4:35b-a3b"
    assert payload["keep_alive"] == "5m"
    assert payload["options"]["num_ctx"] == 12288


@pytest.mark.asyncio
async def test_gatekeeper_stage1_rejects_defense_and_12_16_month_without_llm(
    tmp_path: Path,
):
    store = _make_profile_store(tmp_path)

    class FailingLLMClient:
        settings = Settings(_env_file=None)

        async def chat_json(self, *args, **kwargs):
            raise AssertionError("LLM must not be called for Stage 1 hard rejections")

    gatekeeper = Gatekeeper(llm_client=FailingLLMClient(), profile_store=store, threshold=70)

    defense_res = await gatekeeper.evaluate(
        job_title="Embedded Firmware Intern (4-Month)",
        company="L3Harris",
        jd_text="Develop C++ firmware for avionics platforms. 4-month co-op term.",
    )
    assert isinstance(defense_res, GatekeeperResult)
    assert defense_res.decision == "REJECTED"
    assert defense_res.reject_reason is not None
    assert "defense" in defense_res.reject_reason.lower()

    term_16_res = await gatekeeper.evaluate(
        job_title="Firmware Co-op (16-Month)",
        company="AMD",
        jd_text="Work on bare-metal C firmware and FreeRTOS drivers.",
    )
    assert term_16_res.decision == "REJECTED"
    assert term_16_res.term_months == "16"
    assert term_16_res.term_unknown is False

    term_12_res = await gatekeeper.evaluate(
        job_title="Embedded Systems Intern",
        company="Rivian",
        jd_text="This is a 12-month continuous co-op internship starting May 2027.",
    )
    assert term_12_res.decision == "REJECTED"
    assert term_12_res.term_months == "12"
    assert term_12_res.term_unknown is False


@pytest.mark.asyncio
async def test_gatekeeper_parses_fenced_json_and_defaults_unknown_term(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    store = _make_profile_store(tmp_path)
    queued_responses: list[str] = [
        # 1. Omitted term_months inside fenced ```json``` -> SCOUTED + term_unknown=True
        """Here is the evaluation:
```json
{
  "fit_score": 82,
  "career_ops_tier": 2,
  "clearance_or_citizenship_required": false,
  "defense_contractor": false,
  "rubric": [{"section": "A", "name": "Core Firmware Fit", "score": 85, "notes": "Strong STM32 match"}],
  "matched_keywords": ["C", "STM32", "FreeRTOS"],
  "missing_keywords": ["Zephyr"],
  "drafted_answers": [{"question": "Why firmware?", "answer": "Built bare-metal STM32 OTA bootloader."}]
}
```""",
        # 2. fit_score=74 + term_months="4" -> READY_FOR_REVIEW
        """```json
{
  "term_months": "4",
  "fit_score": 74,
  "career_ops_tier": 2,
  "clearance_or_citizenship_required": false,
  "defense_contractor": false,
  "rubric": [{"section": "A", "name": "Core Firmware Fit", "score": 74, "notes": "Good match"}],
  "matched_keywords": ["C++", "DMA"],
  "missing_keywords": [],
  "drafted_answers": []
}
```""",
        # 3. fit_score=65 + term_months="4" -> SCOUTED
        """```json
{
  "term_months": "4",
  "fit_score": 65,
  "career_ops_tier": 3,
  "clearance_or_citizenship_required": false,
  "defense_contractor": false,
  "rubric": [{"section": "A", "name": "Core Firmware Fit", "score": 65, "notes": "Partial match"}],
  "matched_keywords": ["Python"],
  "missing_keywords": ["PCIe"],
  "drafted_answers": []
}
```""",
        # 4. clearance_or_citizenship_required=True -> REJECTED regardless of fit_score
        """```json
{
  "term_months": "4",
  "fit_score": 91,
  "career_ops_tier": 1,
  "clearance_or_citizenship_required": true,
  "defense_contractor": false,
  "reject_reason": "Requires active secret clearance and US citizenship.",
  "rubric": [],
  "matched_keywords": ["C", "RTOS"],
  "missing_keywords": [],
  "drafted_answers": []
}
```""",
        # 5. refresh_answer_bank response
        """```json
{
  "firmware_debugging": "Used logic analyzer and JTAG SWD to diagnose STM32 DMA bus faults.",
  "hardware_bring_up": "Designed 4-layer Altium PCB shield and validated SPI/I2C rails.",
  "ota_rtos": "Implemented Dual-A/B OTA bootloader with VTOR relocation and FreeRTOS tasks.",
  "coop_availability": "Available for 4-month or 8-month terms starting Jan 2027 or May 2027 (J-1 eligible)."
}
```""",
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        content = queued_responses.pop(0)
        return httpx.Response(
            200,
            json={"message": {"role": "assistant", "content": content}},
        )

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def patched_async_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", patched_async_client)

    settings = Settings(_env_file=None)
    llm_client = OllamaClient(settings)
    gatekeeper = Gatekeeper(llm_client=llm_client, profile_store=store, threshold=70)

    # 1. Omitted term_months -> SCOUTED + term_unknown=True
    res_unknown = await gatekeeper.evaluate(
        job_title="Firmware Engineering Intern",
        company="NVIDIA",
        jd_text="Work on RTX GPU low-level bare-metal C/C++ firmware and RTOS.",
    )
    assert res_unknown.decision == "SCOUTED"
    assert res_unknown.term_months == "unknown"
    assert res_unknown.term_unknown is True
    assert res_unknown.fit_score == 82

    # 2. fit_score=74 + term_months="4" -> READY_FOR_REVIEW
    res_ready = await gatekeeper.evaluate(
        job_title="Embedded Firmware Intern (4-Month)",
        company="Tenstorrent",
        jd_text="4-month co-op working on RISC-V firmware.",
    )
    assert res_ready.decision == "READY_FOR_REVIEW"
    assert res_ready.term_months == "4"
    assert res_ready.term_unknown is False
    assert res_ready.fit_score == 74

    # 3. fit_score=65 + term_months="4" -> REJECTED (anything under 70 is rejected)
    res_below = await gatekeeper.evaluate(
        job_title="Validation Intern (4-Month)",
        company="AMD",
        jd_text="4-month co-op in post-silicon validation.",
    )
    assert res_below.decision == "REJECTED"
    assert res_below.term_months == "4"
    assert res_below.term_unknown is False
    assert res_below.fit_score == 65

    # 4. clearance_or_citizenship_required=True -> REJECTED
    res_clearance = await gatekeeper.evaluate(
        job_title="Flight Firmware Intern (4-Month)",
        company="SpaceCorp",
        jd_text="4-month internship working on satellite RTOS.",
    )
    assert res_clearance.decision == "REJECTED"
    assert res_clearance.reject_reason is not None

    # 5. Answer bank refresh
    bank = await gatekeeper.refresh_answer_bank(store.load())
    assert set(bank.keys()) >= {
        "firmware_debugging",
        "hardware_bring_up",
        "ota_rtos",
        "coop_availability",
    }
    assert all(isinstance(v, str) and len(v) > 0 for v in bank.values())


@pytest.mark.asyncio
async def test_gatekeeper_regression_rtx_title_graduation_boilerplate_compound_ranges_and_coercion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    store = _make_profile_store(tmp_path)

    # Stage 1 still rejects actual RTX defense company & RTX Corporation title without LLM
    class FailingLLMClient:
        settings = Settings(_env_file=None)

        async def chat_json(self, *args, **kwargs):
            raise AssertionError("LLM must not be invoked for Stage 1 rejections")

    stage1_gk = Gatekeeper(llm_client=FailingLLMClient(), profile_store=store, threshold=70)
    rtx_company = await stage1_gk.evaluate(
        job_title="Firmware Intern (4-Month)",
        company="RTX",
        jd_text="4-month embedded firmware internship.",
    )
    assert rtx_company.decision == "REJECTED"

    rtx_corp_title = await stage1_gk.evaluate(
        job_title="RTX Corporation Firmware Intern (4-Month)",
        company="Undisclosed",
        jd_text="4-month embedded firmware internship.",
    )
    assert rtx_corp_title.decision == "REJECTED"

    # Stage 2 regression responses for cases that MUST pass Stage 1 + exercise robust coercion
    queued_responses: list[str] = [
        # 1. GeForce RTX Firmware Intern at NVIDIA + stringified booleans + float fit_score + "4 months"
        """```json
{
  "term_months": "4 months",
  "fit_score": "74.6",
  "career_ops_tier": "2.0",
  "clearance_or_citizenship_required": "false",
  "defense_contractor": "no",
  "rubric": [],
  "matched_keywords": ["C", "Firmware"],
  "missing_keywords": [],
  "drafted_answers": []
}
```""",
        # 2. Graduation boilerplate JD (Summer 2027, 12 months remaining) -> passes Stage 1 -> READY_FOR_REVIEW
        """```json
{
  "term_months": "4",
  "fit_score": 81,
  "clearance_or_citizenship_required": "no",
  "defense_contractor": "false"
}
```""",
        # 3. Compound range in title ("8-12 Months") -> passes Stage 1 -> Stage 2 evaluates
        """```json
{
  "term_months": 8.0,
  "fit_score": 78,
  "clearance_or_citizenship_required": false,
  "defense_contractor": false
}
```""",
        # 4. Compound list in JD ("4, 8, or 12 months") with Stage 2 returning "16-month" -> REJECTED
        """```json
{
  "term_months": "16-month",
  "fit_score": 85,
  "clearance_or_citizenship_required": false,
  "defense_contractor": false
}
```""",
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        content = queued_responses.pop(0)
        return httpx.Response(
            200,
            json={"message": {"role": "assistant", "content": content}},
        )

    transport = httpx.MockTransport(handler)
    real_async_client = httpx.AsyncClient

    def patched_async_client(*args, **kwargs):
        kwargs["transport"] = transport
        return real_async_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", patched_async_client)

    gatekeeper = Gatekeeper(
        llm_client=OllamaClient(Settings(_env_file=None)),
        profile_store=store,
        threshold=70,
    )

    # 1. "GeForce RTX Firmware Intern" at NVIDIA must NOT be Stage-1 rejected
    res_rtx_gpu = await gatekeeper.evaluate(
        job_title="GeForce RTX Firmware Intern",
        company="NVIDIA",
        jd_text="Develop bare-metal C/C++ GPU firmware for RTX platforms.",
    )
    assert res_rtx_gpu.decision == "READY_FOR_REVIEW"
    assert res_rtx_gpu.term_months == "4"
    assert res_rtx_gpu.term_unknown is False
    assert res_rtx_gpu.fit_score == 75
    assert res_rtx_gpu.career_ops_tier == 2

    # 2. Graduation boilerplate ("within 12 months" / "12 months remaining") must NOT trigger Stage 1
    res_grad = await gatekeeper.evaluate(
        job_title="Embedded Firmware Intern (Summer 2027)",
        company="AMD",
        jd_text="Must be graduating within 12 months of graduation or have at least 12 months remaining.",
    )
    assert res_grad.decision == "READY_FOR_REVIEW"
    assert res_grad.term_months == "4"

    # 3. Compound range in title ("8-12 Months") must NOT trigger Stage 1
    res_compound_title = await gatekeeper.evaluate(
        job_title="Firmware Co-op (8-12 Months)",
        company="Tenstorrent",
        jd_text="Work on RISC-V firmware bring-up.",
    )
    assert res_compound_title.decision == "READY_FOR_REVIEW"
    assert res_compound_title.term_months == "8"

    # 4. Compound list in JD ("4, 8, or 12 months") reaches Stage 2. The model says
    # "16", but the posting itself offers 4/8 months: what the posting states wins.
    res_compound_jd = await gatekeeper.evaluate(
        job_title="Embedded Intern",
        company="Rivian",
        jd_text="Open to 4, 8, or 12 months co-op durations.",
    )
    assert res_compound_jd.decision == "READY_FOR_REVIEW"
    assert res_compound_jd.term_months == "4"
    assert res_compound_jd.term_unknown is False
    assert len(queued_responses) == 0
