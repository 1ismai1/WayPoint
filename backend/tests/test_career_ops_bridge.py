from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.config import Settings
from app.db.models import Job, JobStatus
from app.services.career_ops_bridge import (
    CareerOpsBridge,
    ScannedPosting,
    TailoredPdfResult,
)
from app.services.llm_client import OllamaClient
from app.services.profile_store import CandidateProfile, ProfileStore


def _make_bridge_env(tmp_path: Path, *, with_cv_md: bool = True) -> tuple[Settings, ProfileStore, Path]:
    career_ops_dir = tmp_path / "career-ops"
    (career_ops_dir / "data").mkdir(parents=True, exist_ok=True)
    resumes_dir = tmp_path / "resumes"
    resumes_dir.mkdir(parents=True, exist_ok=True)

    static_resume = resumes_dir / "Alex_Resume.pdf"
    static_resume.write_bytes(b"%PDF-1.4\n%static-verified-resume\n")

    if with_cv_md:
        (career_ops_dir / "cv.md").write_text(
            "# CV -- Alex\n\n"
            "## Summary\n\n"
            "Computer Engineering student building bare-metal STM32 firmware and Altium PCBs.\n\n"
            "## Projects\n\n"
            "### Secure Dual-A/B OTA Firmware Bootloader (STM32)\n"
            "- Implemented CRC32 image verification and VTOR relocation on STM32 Cortex-M4.\n"
            "- Built Go signing server and Python fault-injection test suite.\n\n"
            "### Bare-Metal STM32 IMU Data Logger & Custom Altium PCB Shield\n"
            "- Designed multi-layer Altium PCB shield with SPI/I2C routing.\n"
            "- Achieved <0.06% clock drift calibration using FreeRTOS and DMA.\n\n"
            "## Skills\n\n"
            "- **Embedded:** Bare-metal C, C++, STM32, FreeRTOS, DMA\n"
            "- **Hardware:** Altium Designer, KiCad, Verilog, FPGA\n",
            encoding="utf-8",
        )

    profile_store = ProfileStore(
        profile_path=tmp_path / "profile.local.json",
        example_path=tmp_path / "profile.example.json",
        resumes_dir=resumes_dir,
    )
    profile_store.save(
        CandidateProfile(
            full_name="Alex",
            email="alex@example.com",
            default_resume_filename="Alex_Resume.pdf",
        )
    )

    settings = Settings(
        career_ops_dir=career_ops_dir,
        resumes_dir=resumes_dir,
        sqlite_path=tmp_path / "test.db",
    )
    return settings, profile_store, static_resume


class _FakeProcess:
    def __init__(self, returncode: int = 0, stdout: bytes = b"", stderr: bytes = b"") -> None:
        self.returncode = returncode
        self._stdout = stdout
        self._stderr = stderr
        self.killed = False
        self.waited = False

    async def communicate(self) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr

    def kill(self) -> None:
        self.killed = True

    async def wait(self) -> int:
        self.waited = True
        return self.returncode


@pytest.mark.asyncio
async def test_generate_tailored_pdf_passes_fact_check_and_returns_tailored_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, profile_store, _ = _make_bridge_env(tmp_path)

    mock_llm = SimpleNamespace(
        chat_json=AsyncMock(
            return_value={
                "headline": "Firmware & Embedded Systems Intern (STM32 / Bare-Metal C)",
                "summary": "Computer Engineering student focusing on bare-metal STM32 firmware, FreeRTOS, DMA, and Altium PCB bring-up.",
                "project_order": [
                    "Bare-Metal STM32 IMU Data Logger & Custom Altium PCB Shield",
                    "Secure Dual-A/B OTA Firmware Bootloader (STM32)",
                ],
                "highlighted_bullets": [
                    {
                        "project_or_role": "Bare-Metal STM32 IMU Data Logger & Custom Altium PCB Shield",
                        "bullets": [
                            "Achieved <0.06% clock drift calibration using FreeRTOS and DMA.",
                            "Designed multi-layer Altium PCB shield with SPI/I2C routing.",
                        ],
                    },
                    {
                        "project_or_role": "Secure Dual-A/B OTA Firmware Bootloader (STM32)",
                        "bullets": [
                            "Implemented CRC32 image verification and VTOR relocation on STM32 Cortex-M4.",
                            "Built Go signing server and Python fault-injection test suite.",
                        ],
                    },
                ],
                "skills_order": [
                    "Embedded: Bare-metal C, C++, STM32, FreeRTOS, DMA",
                    "Hardware: Altium Designer, KiCad, Verilog, FPGA",
                ],
            }
        )
    )

    recorded_calls: list[tuple[tuple[str, ...], str | None]] = []

    async def fake_exec(*args: str, **kwargs):
        recorded_calls.append((args, kwargs.get("cwd")))
        script_name = args[1]
        if "verify-cv-facts.mjs" in script_name:
            return _FakeProcess(returncode=0, stdout=b"CV fact check passed\n")
        if "generate-pdf.mjs" in script_name:
            Path(args[3]).write_bytes(b"%PDF-1.4\n%tailored\n")
            return _FakeProcess(returncode=0, stdout=b"PDF generated\n")
        raise AssertionError(f"Unexpected command: {args}")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    bridge = CareerOpsBridge(settings=settings, llm_client=mock_llm, profile_store=profile_store)
    result = await bridge.generate_tailored_pdf(
        job_id=42,
        company="Tenstorrent Inc.",
        jd_text="Seeking Firmware Co-op with STM32, FreeRTOS, DMA, and C experience.",
    )

    assert isinstance(result, TailoredPdfResult)
    assert result.used_fallback is False
    assert result.fact_check_passed is True
    assert result.diff_report is None
    assert result.pdf_path.parent == (settings.career_ops_dir / "output").resolve()
    assert result.pdf_path.suffix == ".pdf"

    assert len(recorded_calls) == 2
    verify_args, verify_cwd = recorded_calls[0]
    pdf_args, pdf_cwd = recorded_calls[1]
    assert verify_cwd == str(settings.career_ops_dir)
    assert pdf_cwd == str(settings.career_ops_dir)
    assert verify_args[0] == "node"
    assert verify_args[1] == "verify-cv-facts.mjs"
    assert "--source" in verify_args
    assert str(settings.career_ops_dir / "cv.md") in verify_args

    html_path = Path(verify_args[2])
    assert html_path.is_file()
    rendered_html = html_path.read_text(encoding="utf-8")
    assert "Bare-Metal STM32 IMU Data Logger" in rendered_html
    assert "section-title" in rendered_html

    assert pdf_args[0] == "node"
    assert pdf_args[1] == "generate-pdf.mjs"
    assert pdf_args[2] == str(html_path)
    assert pdf_args[3] == str(result.pdf_path)
    mock_llm.chat_json.assert_awaited_once()


@pytest.mark.asyncio
async def test_generate_tailored_pdf_falls_back_to_static_when_verify_facts_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, profile_store, static_resume = _make_bridge_env(tmp_path)

    mock_llm = SimpleNamespace(
        chat_json=AsyncMock(
            return_value={
                "headline": "Firmware Intern",
                "summary": "Achieved 99% speedup on bootloader.",
                "project_order": [],
                "highlighted_bullets": [],
                "skills_order": [],
            }
        )
    )

    called_scripts: list[str] = []

    async def fake_exec(*args: str, **kwargs):
        called_scripts.append(args[1])
        if "verify-cv-facts.mjs" in args[1]:
            return _FakeProcess(
                returncode=1,
                stdout=b"",
                stderr=b"CV fact check failed\n  - Unverified metric: 99% speedup\n",
            )
        raise AssertionError("generate-pdf.mjs should not run after verify-cv-facts fails")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    bridge = CareerOpsBridge(settings=settings, llm_client=mock_llm, profile_store=profile_store)
    result = await bridge.generate_tailored_pdf(
        job_id="77",
        company="NVIDIA",
        jd_text="Firmware intern role.",
    )

    assert result.fact_check_passed is False
    assert result.used_fallback is True
    assert result.pdf_path == static_resume.resolve()
    assert result.diff_report is not None
    assert "Unverified metric: 99% speedup" in result.diff_report
    assert called_scripts == ["verify-cv-facts.mjs"]


@pytest.mark.asyncio
async def test_generate_tailored_pdf_falls_back_on_llm_error_timeout_and_sanitizes_paths(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, profile_store, static_resume = _make_bridge_env(tmp_path)

    # 1. LLM error -> static fallback
    failing_llm = SimpleNamespace(chat_json=AsyncMock(side_effect=RuntimeError("Ollama unavailable")))
    bridge = CareerOpsBridge(settings=settings, llm_client=failing_llm, profile_store=profile_store)
    res_llm_err = await bridge.generate_tailored_pdf(
        job_id="../../etc/passwd",
        company="../Evil|Corp",
        jd_text="Embedded role",
    )
    assert res_llm_err.used_fallback is True
    assert res_llm_err.fact_check_passed is False
    assert res_llm_err.pdf_path == static_resume.resolve()
    assert "Ollama unavailable" in (res_llm_err.diff_report or "")

    # 2. Subprocess timeout -> kill process and static fallback; path sanitized
    ok_llm = SimpleNamespace(
        chat_json=AsyncMock(
            return_value={
                "headline": "Embedded Intern",
                "summary": "Bare-metal C firmware.",
                "project_order": [],
                "highlighted_bullets": [],
                "skills_order": [],
            }
        )
    )
    slow_proc = _FakeProcess()

    async def slow_communicate():
        await asyncio.sleep(5.0)
        return b"", b""

    slow_proc.communicate = slow_communicate  # type: ignore[method-assign]

    seen_html_paths: list[Path] = []

    async def fake_exec_timeout(*args: str, **kwargs):
        seen_html_paths.append(Path(args[2]))
        return slow_proc

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec_timeout)

    bridge_timeout = CareerOpsBridge(settings=settings, llm_client=ok_llm, profile_store=profile_store)
    res_timeout = await bridge_timeout.generate_tailored_pdf(
        job_id="../../etc/passwd",
        company="../Evil/Corp",
        jd_text="Embedded role",
        timeout_seconds=0.01,
    )

    assert res_timeout.used_fallback is True
    assert res_timeout.fact_check_passed is False
    assert res_timeout.pdf_path == static_resume.resolve()
    assert slow_proc.killed is True
    assert slow_proc.waited is True
    assert len(seen_html_paths) == 1
    output_dir = (settings.career_ops_dir / "output").resolve()
    assert seen_html_paths[0].resolve().is_relative_to(output_dir)
    assert ".." not in seen_html_paths[0].name


def test_export_applications_ledger_writes_deterministic_markdown_table(tmp_path: Path) -> None:
    settings, profile_store, _ = _make_bridge_env(tmp_path)
    bridge = CareerOpsBridge(
        settings=settings,
        llm_client=OllamaClient(settings),
        profile_store=profile_store,
    )

    t1 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 2, 12, 0, tzinfo=timezone.utc)
    t3 = datetime(2026, 12, 3, 14, 0, tzinfo=timezone.utc)

    jobs_a = [
        Job(
            id=3,
            url="https://example.com/jobs/3",
            title="Hardware | Validation\nIntern",
            company="Acme | Semi\r\nCorp",
            location="Toronto | ON",
            status=JobStatus.SKIPPED,
            fit_score=72,
            notes="Skipped due to 16-month term |\nrecheck later",
            created_at=t3,
            updated_at=t3,
        ),
        Job(
            id=1,
            url="https://example.com/jobs/1",
            title="Firmware Intern",
            company="Tenstorrent",
            location="Toronto, ON",
            status=JobStatus.INTERVIEW,
            fit_score=94,
            resume_path=str(tmp_path / "resumes" / "Alex_Resume.pdf"),
            notes="Phone screen scheduled",
            created_at=t1,
            updated_at=t1,
        ),
        Job(
            id=2,
            url="https://example.com/jobs/2",
            title="Embedded Co-op",
            company="Rivian",
            location="Palo Alto, CA",
            status=JobStatus.SUBMITTED,
            fit_score=88,
            notes="Applied via Workday",
            created_at=t2,
            updated_at=t2,
        ),
    ]
    jobs_b = list(reversed(jobs_a))

    out_path = tmp_path / "custom" / "applications.md"
    returned_a = bridge.export_applications_ledger(jobs_a, output_path=out_path)
    content_a = out_path.read_text(encoding="utf-8")

    returned_b = bridge.export_applications_ledger(jobs_b, output_path=out_path)
    content_b = out_path.read_text(encoding="utf-8")

    assert returned_a == out_path
    assert returned_b == out_path
    assert content_a == content_b

    table_lines = [line for line in content_a.splitlines() if line.startswith("|")]
    assert len(table_lines) == 5  # header + separator + 3 data rows
    header_cols = len(table_lines[0].split("|"))
    for line in table_lines:
        assert len(line.split("|")) == header_cols

    assert "SUBMITTED" in content_a
    assert "INTERVIEW" in content_a
    assert "SKIPPED" in content_a
    assert "Acme / Semi Corp" in content_a
    assert "Hardware / Validation Intern" in content_a

    # Default output_path writes to career_ops_dir / "applications.md"
    default_out = bridge.export_applications_ledger(jobs_a)
    assert default_out == settings.career_ops_dir / "applications.md"
    assert default_out.is_file()


@pytest.mark.asyncio
async def test_run_scan_parses_json_receipt_tsv_and_stdout_postings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, profile_store, _ = _make_bridge_env(tmp_path)
    bridge = CareerOpsBridge(
        settings=settings,
        llm_client=OllamaClient(settings),
        profile_store=profile_store,
    )

    # 1. career-ops --json receipt + data/pipeline.md enrichment
    (settings.career_ops_dir / "data" / "pipeline.md").write_text(
        "# Pipeline\n\n## Pending\n\n"
        "- [ ] https://jobs.lever.co/acme/1 | Acme Semi | Firmware Engineering Intern | Toronto, ON\n"
        "- [ ] https://boards.greenhouse.io/beta/jobs/2 | Beta Robotics | Embedded Co-op | Remote\n",
        encoding="utf-8",
    )
    receipt = {
        "version": "careerops.scan.receipt@1",
        "date": "2026-12-06",
        "scanned": 2,
        "added": 2,
        "added_urls": [
            "https://jobs.lever.co/acme/1",
            "https://boards.greenhouse.io/beta/jobs/2",
        ],
        "errors": [],
    }

    async def fake_scan_receipt(*args: str, **kwargs):
        assert args[0] == "node"
        assert args[1] == "scan.mjs"
        assert kwargs.get("cwd") == str(settings.career_ops_dir)
        return _FakeProcess(returncode=0, stdout=json.dumps(receipt).encode("utf-8"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_scan_receipt)
    postings = await bridge.run_scan()

    assert len(postings) == 2
    assert isinstance(postings[0], ScannedPosting)
    assert postings[0].url == "https://jobs.lever.co/acme/1"
    assert postings[0].company == "Acme Semi"
    assert postings[0].title == "Firmware Engineering Intern"
    assert postings[0].location == "Toronto, ON"
    assert postings[1].company == "Beta Robotics"
    assert postings[1].title == "Embedded Co-op"

    # 2. Direct TSV stdout output
    tsv_stdout = (
        "url\ttitle\tcompany\tlocation\tsource\n"
        "https://jobs.ashbyhq.com/gamma/99\tSilicon Validation Intern\tGamma Chips\tAustin, TX\tashby\n"
    ).encode("utf-8")

    async def fake_scan_tsv(*args: str, **kwargs):
        return _FakeProcess(returncode=0, stdout=tsv_stdout)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_scan_tsv)
    tsv_postings = await bridge.run_scan()
    assert len(tsv_postings) == 1
    assert tsv_postings[0].title == "Silicon Validation Intern"
    assert tsv_postings[0].company == "Gamma Chips"
    assert tsv_postings[0].source == "ashby"

    # 3. Direct pipeline-style stdout lines
    stdout_lines = (
        "- [ ] https://nvidia.wd5.myworkdayjobs.com/job/123 | NVIDIA | Firmware Intern | Santa Clara, CA\n"
    ).encode("utf-8")

    async def fake_scan_lines(*args: str, **kwargs):
        return _FakeProcess(returncode=0, stdout=stdout_lines)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_scan_lines)
    line_postings = await bridge.run_scan()
    assert len(line_postings) == 1
    assert line_postings[0].company == "NVIDIA"
    assert line_postings[0].location == "Santa Clara, CA"

    # 4. Non-zero fatal exit raises RuntimeError
    async def fake_scan_fail(*args: str, **kwargs):
        return _FakeProcess(returncode=1, stderr=b"Fatal: portals.yml missing\n")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_scan_fail)
    with pytest.raises(RuntimeError, match="scan.mjs failed"):
        await bridge.run_scan()

    # 5. Exit code 2 with valid partial receipt still returns postings
    partial_receipt = {
        "version": "careerops.scan.receipt@1",
        "date": "2026-12-06",
        "scanned": 2,
        "added": 1,
        "added_urls": ["https://jobs.lever.co/acme/1"],
        "errors": [{"company": "BrokenCo", "error": "timeout"}],
    }

    async def fake_scan_partial(*args: str, **kwargs):
        return _FakeProcess(returncode=2, stdout=json.dumps(partial_receipt).encode("utf-8"))

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_scan_partial)
    partial_postings = await bridge.run_scan()
    assert len(partial_postings) == 1
    assert partial_postings[0].url == "https://jobs.lever.co/acme/1"

    # 6. Scan timeout kills subprocess and raises TimeoutError
    slow_scan = _FakeProcess()

    async def slow_scan_comm():
        await asyncio.sleep(5.0)
        return b"", b""

    slow_scan.communicate = slow_scan_comm  # type: ignore[method-assign]

    async def fake_scan_timeout(*args: str, **kwargs):
        return slow_scan

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_scan_timeout)
    with pytest.raises(TimeoutError, match="scan.mjs timed out"):
        await bridge.run_scan(timeout_seconds=0.01)
    assert slow_scan.killed is True
    assert slow_scan.waited is True


@pytest.mark.asyncio
async def test_generate_tailored_pdf_falls_back_when_generate_pdf_fails(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, profile_store, static_resume = _make_bridge_env(tmp_path)
    mock_llm = SimpleNamespace(
        chat_json=AsyncMock(
            return_value={
                "headline": "Firmware Intern",
                "summary": "Bare-metal STM32 firmware.",
                "project_order": [],
                "highlighted_bullets": [],
                "skills_order": [],
            }
        )
    )

    async def fake_exec(*args: str, **kwargs):
        if "verify-cv-facts.mjs" in args[1]:
            return _FakeProcess(returncode=0, stdout=b"CV fact check passed\n")
        if "generate-pdf.mjs" in args[1]:
            return _FakeProcess(returncode=1, stderr=b"Playwright browser missing\n")
        raise AssertionError(f"Unexpected command: {args}")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    bridge = CareerOpsBridge(settings=settings, llm_client=mock_llm, profile_store=profile_store)
    result = await bridge.generate_tailored_pdf(
        job_id=88,
        company="AMD",
        jd_text="Firmware co-op.",
    )

    assert result.used_fallback is True
    assert result.fact_check_passed is False
    assert result.pdf_path == static_resume.resolve()
    assert "Playwright browser missing" in (result.diff_report or "")


@pytest.mark.asyncio
async def test_generate_tailored_pdf_falls_back_when_generate_pdf_exits_zero_without_pdf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings, profile_store, static_resume = _make_bridge_env(tmp_path)
    output_dir = settings.career_ops_dir / "output"
    output_dir.mkdir(parents=True, exist_ok=True)
    stale_pdf = output_dir / "cv-99-Rivian.pdf"
    stale_pdf.write_bytes(b"%PDF-1.4\n%stale\n")

    mock_llm = SimpleNamespace(
        chat_json=AsyncMock(
            return_value={
                "headline": "Firmware Intern",
                "summary": "Bare-metal STM32 firmware.",
                "project_order": [],
                "highlighted_bullets": [],
                "skills_order": [],
            }
        )
    )

    async def fake_exec(*args: str, **kwargs):
        if "verify-cv-facts.mjs" in args[1]:
            return _FakeProcess(returncode=0, stdout=b"CV fact check passed\n")
        if "generate-pdf.mjs" in args[1]:
            # Simulate generate-pdf.mjs writing an overflow draft and exiting 0 without writing args[3]
            return _FakeProcess(
                returncode=0,
                stdout=b"",
                stderr=b"Page budget overflow: wrote cv-99-Rivian.pdf.overflow.pdf\n",
            )
        raise AssertionError(f"Unexpected command: {args}")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    bridge = CareerOpsBridge(settings=settings, llm_client=mock_llm, profile_store=profile_store)
    result = await bridge.generate_tailored_pdf(
        job_id=99,
        company="Rivian",
        jd_text="Firmware intern.",
    )

    assert not stale_pdf.exists()
    assert result.used_fallback is True
    assert result.fact_check_passed is False
    assert result.pdf_path == static_resume.resolve()
    assert "overflow" in (result.diff_report or "").lower()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_patch",
    [
        ["not", "a", "dict"],
        None,
        {"headline": "Firmware", "skills_order": "C, C++"},
        {"headline": "Firmware", "project_order": 123},
        {
            "headline": "Firmware",
            "highlighted_bullets": [{"project_or_role": "Proj", "bullets": "single-string"}],
        },
        {"headline": "Firmware", "highlighted_bullets": "bad"},
    ],
)
async def test_generate_tailored_pdf_falls_back_on_malformed_llm_patch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    bad_patch,
) -> None:
    settings, profile_store, static_resume = _make_bridge_env(tmp_path)
    mock_llm = SimpleNamespace(chat_json=AsyncMock(return_value=bad_patch))

    async def fail_if_called(*args: str, **kwargs):
        raise AssertionError("Subprocess should not run when LLM patch is malformed")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fail_if_called)

    bridge = CareerOpsBridge(settings=settings, llm_client=mock_llm, profile_store=profile_store)
    result = await bridge.generate_tailored_pdf(
        job_id=101,
        company="Qualcomm",
        jd_text="Embedded firmware.",
    )

    assert result.used_fallback is True
    assert result.fact_check_passed is False
    assert result.pdf_path == static_resume.resolve()
    assert "LLM tailoring failed" in (result.diff_report or "")


