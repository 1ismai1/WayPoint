from __future__ import annotations

import asyncio
import csv
import html
import io
import json
import logging
import re
from pathlib import Path
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.config import Settings
from app.db.models import Job
from app.services.llm_client import OllamaClient
from app.services.profile_store import CandidateProfile, ProfileStore

logger = logging.getLogger(__name__)

_SLUG_UNSAFE_RE = re.compile(r"[^A-Za-z0-9_-]+")
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_PIPE_SEP_RE = re.compile(r"\s*\|\s*")
_NEWLINE_RE = re.compile(r"[\r\n]+")
_PIPELINE_LINE_RE = re.compile(r"^\s*-\s*\[[ xX]\]\s+(.+)$")

_SYSTEM_TAILOR_PROMPT = """You are a strict CV tailoring assistant.
Reorder and emphasize ONLY facts, projects, skills, and metrics already present in the candidate's cv.md and profile.
RULES:
1. NEVER invent employers, job titles, dates, degrees, certifications, tools, percentages, or numeric metrics.
2. Preserve all numeric figures and technical claims verbatim from the source text.
3. Avoid generic buzzwords such as: leverage, spearhead, synergy, cutting-edge, results-driven, passionate about, demonstrated ability, orchestrated, championed, utilized.
4. Keep wording concise, concrete, and strictly single-column CV ready."""

_TAILOR_SCHEMA_HINT = """{
  "headline": "string",
  "summary": "string",
  "project_order": ["string (exact project headings from cv.md ordered by JD relevance)"],
  "highlighted_bullets": [
    {
      "project_or_role": "string (exact heading from cv.md)",
      "bullets": ["string (existing bullets reordered/tightened without adding new numbers or tools)"]
    }
  ],
  "skills_order": ["string (existing skill lines ordered by JD relevance)"]
}"""


class ScannedPosting(BaseModel):
    """Normalized job posting parsed from career-ops scan output."""

    title: str
    company: str
    url: str
    location: str = ""
    source: str = "career-ops"
    posted_at: str | None = None


class TailoredPdfResult(BaseModel):
    """Result of fact-checked tailored CV generation or static PDF fallback."""

    pdf_path: Path
    used_fallback: bool
    fact_check_passed: bool
    diff_report: str | None = None


class _HighlightedBulletsPatch(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")

    project_or_role: str
    bullets: list[str] | None = None


class _TailorPatch(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")

    headline: str | None = None
    summary: str | None = None
    project_order: list[str] | None = None
    highlighted_bullets: list[_HighlightedBulletsPatch] | None = None
    skills_order: list[str] | None = None


def _status_value(status: object) -> str:
    """Return the plain enum value ("SUBMITTED"), never "JobStatus.SUBMITTED"."""
    if status is None:
        return ""
    return str(getattr(status, "value", status))


def _sanitize_slug(raw: str | int, fallback: str, max_len: int = 48) -> str:
    cleaned = _SLUG_UNSAFE_RE.sub("-", str(raw)).strip(".-_")
    cleaned = re.sub(r"-{2,}", "-", cleaned)
    if not cleaned or cleaned in {".", ".."}:
        return fallback
    return cleaned[:max_len].rstrip(".-_") or fallback


def _sanitize_markdown_cell(value: object) -> str:
    text = _NEWLINE_RE.sub(" ", str(value or ""))
    text = _CONTROL_CHARS_RE.sub("", text)
    text = _PIPE_SEP_RE.sub(" / ", text)
    text = re.sub(r"\s{2,}", " ", text).strip()
    return text


def _strip_md_bold(text: str) -> str:
    return re.sub(r"\*\*(.+?)\*\*", r"\1", text).strip()


def _parse_cv_markdown(cv_text: str) -> dict[str, Any]:
    """Parse career-ops/cv.md into summary, projects, and skills blocks."""
    summary_lines: list[str] = []
    projects: list[dict[str, Any]] = []
    skills: list[str] = []

    current_section: str | None = None
    current_project: dict[str, Any] | None = None

    for raw_line in cv_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("## "):
            heading = line[3:].strip().lower()
            current_project = None
            if "summary" in heading:
                current_section = "summary"
            elif "project" in heading:
                current_section = "projects"
            elif "skill" in heading:
                current_section = "skills"
            else:
                current_section = "other"
            continue

        if current_section == "summary":
            if not line.startswith("#"):
                summary_lines.append(line)
        elif current_section == "projects":
            if line.startswith("### "):
                current_project = {"name": line[4:].strip(), "bullets": []}
                projects.append(current_project)
            elif line.startswith("- ") and current_project is not None:
                current_project["bullets"].append(line[2:].strip())
        elif current_section == "skills":
            if line.startswith("- "):
                skills.append(_strip_md_bold(line[2:].strip()))

    return {
        "summary": " ".join(summary_lines).strip(),
        "projects": projects,
        "skills": skills,
    }


def _order_projects(
    source_projects: list[dict[str, Any]],
    patch: dict[str, Any],
) -> list[dict[str, Any]]:
    highlighted_map: dict[str, list[str]] = {}
    for entry in patch.get("highlighted_bullets") or []:
        if not isinstance(entry, dict):
            continue
        name = str(entry.get("project_or_role") or "").strip()
        bullets = [str(b).strip() for b in (entry.get("bullets") or []) if str(b).strip()]
        if name and bullets:
            highlighted_map[name.lower()] = bullets

    source_by_lower = {p["name"].lower(): p for p in source_projects}
    ordered: list[dict[str, Any]] = []
    seen: set[str] = set()

    for name in patch.get("project_order") or []:
        key = str(name).strip().lower()
        if key in source_by_lower and key not in seen:
            proj = source_by_lower[key]
            ordered.append(
                {
                    "name": proj["name"],
                    "bullets": highlighted_map.get(key, proj["bullets"]),
                }
            )
            seen.add(key)

    for proj in source_projects:
        key = proj["name"].lower()
        if key not in seen:
            ordered.append(
                {
                    "name": proj["name"],
                    "bullets": highlighted_map.get(key, proj["bullets"]),
                }
            )
            seen.add(key)

    if not ordered and highlighted_map:
        for entry in patch.get("highlighted_bullets") or []:
            if isinstance(entry, dict) and entry.get("project_or_role"):
                bullets = [str(b).strip() for b in (entry.get("bullets") or []) if str(b).strip()]
                ordered.append(
                    {"name": str(entry["project_or_role"]).strip(), "bullets": bullets}
                )

    return ordered


def _render_tailored_html(
    profile: CandidateProfile,
    cv_parsed: dict[str, Any],
    patch: dict[str, Any],
) -> str:
    """Render an ATS-safe single-column HTML CV compatible with generate-pdf.mjs."""
    headline = str(patch.get("headline") or profile.headline or "").strip()
    summary = str(patch.get("summary") or cv_parsed.get("summary") or "").strip()

    source_projects = cv_parsed.get("projects") or [
        {"name": item.get("name", ""), "bullets": [item.get("summary", "")] if item.get("summary") else []}
        for item in profile.flagship_artifacts
        if item.get("name")
    ]
    projects = _order_projects(source_projects, patch)

    skills_patch = [str(s).strip() for s in (patch.get("skills_order") or []) if str(s).strip()]
    skills = skills_patch or (cv_parsed.get("skills") or list(profile.core_stack))

    contact_parts = [p for p in [profile.location, profile.email, profile.github_url, profile.portfolio_url] if p]
    contact_html = " | ".join(html.escape(part) for part in contact_parts)

    project_blocks: list[str] = []
    for proj in projects:
        bullets_html = "".join(
            f"<li>{html.escape(bullet)}</li>" for bullet in proj.get("bullets") or []
        )
        project_blocks.append(
            f'<div class="project-item">'
            f'<h3 class="project-name">{html.escape(proj["name"])}</h3>'
            f"<ul>{bullets_html}</ul>"
            f"</div>"
        )

    skills_html = "".join(f"<li>{html.escape(skill)}</li>" for skill in skills)

    sections_html: list[str] = []
    if summary:
        sections_html.append(
            '<section class="section">'
            '<h2 class="section-title">Summary</h2>'
            f"<p>{html.escape(summary)}</p>"
            "</section>"
        )
    if project_blocks:
        sections_html.append(
            '<section class="section">'
            '<h2 class="section-title">Projects</h2>'
            f'{"".join(project_blocks)}'
            "</section>"
        )
    if skills_html:
        sections_html.append(
            '<section class="section">'
            '<h2 class="section-title">Skills</h2>'
            f"<ul>{skills_html}</ul>"
            "</section>"
        )

    return (
        "<!DOCTYPE html>\n"
        '<html lang="en">\n'
        "<head>\n"
        '<meta charset="UTF-8">\n'
        f"<title>{html.escape(profile.full_name)} - CV</title>\n"
        "<style>\n"
        "  body { font-family: Arial, Helvetica, sans-serif; font-size: 11px; line-height: 1.45; color: #1a1a2e; margin: 0; }\n"
        "  .page { max-width: 740px; margin: 0 auto; }\n"
        "  .header { margin-bottom: 14px; }\n"
        "  .header h1 { font-size: 24px; margin: 0 0 4px 0; }\n"
        "  .header-title { font-size: 13px; font-weight: 600; color: #0e7490; margin-bottom: 6px; }\n"
        "  .contact-row { font-size: 10px; color: #475569; }\n"
        "  .section { margin-top: 12px; }\n"
        "  .section-title { font-size: 13px; text-transform: uppercase; border-bottom: 1px solid #cbd5e1; padding-bottom: 2px; margin-bottom: 6px; }\n"
        "  .project-item { margin-bottom: 8px; }\n"
        "  .project-name { font-size: 11.5px; margin: 0 0 3px 0; }\n"
        "  ul { margin: 0 0 4px 18px; padding: 0; }\n"
        "  li { margin-bottom: 2px; }\n"
        "</style>\n"
        "</head>\n"
        "<body>\n"
        '<div class="page">\n'
        '  <header class="header">\n'
        f"    <h1>{html.escape(profile.full_name)}</h1>\n"
        f'    <div class="header-title">{html.escape(headline)}</div>\n'
        f'    <div class="contact-row">{contact_html}</div>\n'
        "  </header>\n"
        f'  {"".join(sections_html)}\n'
        "</div>\n"
        "</body>\n"
        "</html>\n"
    )


def _load_pipeline_and_history_metadata(career_ops_dir: Path) -> dict[str, dict[str, str]]:
    """Load URL -> {title, company, location, source} from career-ops data files."""
    metadata: dict[str, dict[str, str]] = {}

    scan_history = career_ops_dir / "data" / "scan-history.tsv"
    if scan_history.is_file():
        with scan_history.open(encoding="utf-8", errors="replace") as fh:
            for line_no, line in enumerate(fh):
                line = line.rstrip("\r\n")
                if line_no == 0 and line.startswith("url\t"):
                    continue
                if not line.strip():
                    continue
                cols = line.split("\t")
                url = cols[0].strip() if len(cols) > 0 else ""
                if not url:
                    continue
                metadata[url] = {
                    "source": (cols[2].strip() if len(cols) > 2 and cols[2].strip() else "career-ops"),
                    "title": cols[3].strip() if len(cols) > 3 else "",
                    "company": cols[4].strip() if len(cols) > 4 else "",
                    "location": cols[6].strip() if len(cols) > 6 else "",
                }

    pipeline_md = career_ops_dir / "data" / "pipeline.md"
    if pipeline_md.is_file():
        for line in pipeline_md.read_text(encoding="utf-8", errors="replace").splitlines():
            posting = _parse_pipeline_line(line)
            if posting:
                existing = metadata.get(posting.url, {})
                metadata[posting.url] = {
                    "title": posting.title or existing.get("title", ""),
                    "company": posting.company or existing.get("company", ""),
                    "location": posting.location or existing.get("location", ""),
                    "source": existing.get("source", posting.source),
                    "posted_at": posting.posted_at or existing.get("posted_at") or "",
                }

    return metadata


def posting_date(value: Any) -> str | None:
    """Normalize a source's posting date (ISO string, epoch s/ms, date) to YYYY-MM-DD."""
    if value is None or value == "":
        return None
    try:
        if hasattr(value, "isoformat") and not isinstance(value, str):
            value = str(value.isoformat())
        if isinstance(value, (int, float)):
            if value != value or value <= 0:  # NaN / empty
                return None
            secs = value / 1000 if value > 1e11 else value
            return datetime.fromtimestamp(secs, tz=timezone.utc).date().isoformat()
        text = str(value).strip()
        m = re.match(r"(\d{4}-\d{2}-\d{2})", text)
        if m:
            return m.group(1)
        if text.isdigit():
            return posting_date(int(text))
    except (ValueError, OverflowError, OSError):
        return None
    return None


def _parse_pipeline_line(line: str) -> ScannedPosting | None:
    match = _PIPELINE_LINE_RE.match(line)
    if not match:
        return None
    raw_parts = [part.strip() for part in match.group(1).split("|")]
    parts: list[str] = []
    posted = None
    for part in raw_parts:
        if part.startswith("posted:"):
            posted = posting_date(part[len("posted:"):].strip())
            continue
        if part.startswith(("trust:", "note:")):
            continue
        parts.append(part)
    if not parts or not parts[0].startswith(("http://", "https://")):
        return None
    url = parts[0]
    company = parts[1] if len(parts) > 1 else ""
    title = parts[2] if len(parts) > 2 else ""
    location = parts[3] if len(parts) > 3 else ""
    return ScannedPosting(
        title=title,
        company=company,
        url=url,
        location=location,
        source="career-ops",
        posted_at=posted,
    )


def _postings_from_dict_list(items: list[Any]) -> list[ScannedPosting]:
    postings: list[ScannedPosting] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "").strip()
        if not url:
            continue
        postings.append(
            ScannedPosting(
                title=str(item.get("title") or "").strip(),
                company=str(item.get("company") or "").strip(),
                url=url,
                location=str(item.get("location") or "").strip(),
                source=str(item.get("source") or item.get("portal") or "career-ops").strip(),
                posted_at=posting_date(
                    item.get("posted_at") or item.get("date_posted") or item.get("posted")
                    or item.get("publishedAt") or item.get("published_date")
                ),
            )
        )
    return postings


def _parse_tsv_postings(stdout: str) -> list[ScannedPosting]:
    lines = [line for line in stdout.splitlines() if line.strip() and "\t" in line]
    if not lines:
        return []

    reader = csv.reader(io.StringIO("\n".join(lines)), delimiter="\t")
    rows = [row for row in reader if row]
    if not rows:
        return []

    header = [col.strip().lower() for col in rows[0]]
    has_header = "url" in header and ("title" in header or "company" in header)
    if has_header:
        idx = {name: i for i, name in enumerate(header)}
        postings: list[ScannedPosting] = []
        for row in rows[1:]:
            url_i = idx["url"]
            url = row[url_i].strip() if url_i < len(row) else ""
            if not url:
                continue
            title_i = idx.get("title")
            company_i = idx.get("company")
            location_i = idx.get("location")
            source_i = idx.get("source") if "source" in idx else idx.get("portal")
            postings.append(
                ScannedPosting(
                    title=row[title_i].strip() if title_i is not None and title_i < len(row) else "",
                    company=row[company_i].strip() if company_i is not None and company_i < len(row) else "",
                    url=url,
                    location=row[location_i].strip() if location_i is not None and location_i < len(row) else "",
                    source=(
                        row[source_i].strip()
                        if source_i is not None and source_i < len(row) and row[source_i].strip()
                        else "career-ops"
                    ),
                )
            )
        return postings

    postings = []
    for row in rows:
        url_idx = next((i for i, cell in enumerate(row) if cell.strip().startswith(("http://", "https://"))), None)
        if url_idx is None:
            continue
        url = row[url_idx].strip()
        others = [c.strip() for i, c in enumerate(row) if i != url_idx]
        company = others[0] if len(others) > 0 else ""
        title = others[1] if len(others) > 1 else ""
        location = others[2] if len(others) > 2 else ""
        postings.append(
            ScannedPosting(title=title, company=company, url=url, location=location)
        )
    return postings


def _parse_scan_output(stdout: str, career_ops_dir: Path) -> tuple[list[ScannedPosting], bool, dict[str, Any] | None]:
    stripped = stdout.strip()
    if not stripped:
        return [], False, None

    try:
        parsed = json.loads(stripped)
        if isinstance(parsed, list):
            return _postings_from_dict_list(parsed), True, None
        if isinstance(parsed, dict):
            for key in ("postings", "offers", "jobs", "results"):
                if isinstance(parsed.get(key), list):
                    return _postings_from_dict_list(parsed[key]), True, parsed
            if isinstance(parsed.get("added_urls"), list):
                meta = _load_pipeline_and_history_metadata(career_ops_dir)
                postings: list[ScannedPosting] = []
                for raw_url in parsed["added_urls"]:
                    url = str(raw_url).strip()
                    if not url:
                        continue
                    info = meta.get(url, {})
                    postings.append(
                        ScannedPosting(
                            title=info.get("title", ""),
                            company=info.get("company", ""),
                            url=url,
                            location=info.get("location", ""),
                            source=info.get("source", "career-ops"),
                            posted_at=info.get("posted_at") or None,
                        )
                    )
                return postings, True, parsed
    except json.JSONDecodeError:
        pass

    tsv_postings = _parse_tsv_postings(stripped)
    if tsv_postings:
        return tsv_postings, False, None

    line_postings = [
        p for line in stripped.splitlines() if (p := _parse_pipeline_line(line)) is not None
    ]
    return line_postings, False, None


class CareerOpsBridge:
    """Async subprocess and filesystem bridge for career-ops Node.js scripts."""

    def __init__(
        self,
        settings: Settings,
        llm_client: OllamaClient,
        profile_store: ProfileStore,
    ) -> None:
        self.settings = settings
        self.llm_client = llm_client
        self.profile_store = profile_store

    async def _run_node_script(
        self,
        script: str,
        args: list[str],
        timeout_seconds: float,
    ) -> tuple[int, str, str]:
        proc = await asyncio.create_subprocess_exec(
            "node",
            script,
            *args,
            cwd=str(self.settings.career_ops_dir),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        try:
            stdout_bytes, stderr_bytes = await asyncio.wait_for(
                proc.communicate(),
                timeout=timeout_seconds,
            )
        except asyncio.TimeoutError as exc:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
            raise TimeoutError(f"{script} timed out after {timeout_seconds}s") from exc
        except BaseException:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            try:
                await proc.wait()
            except Exception:  # noqa: BLE001
                pass
            raise

        stdout_text = stdout_bytes.decode("utf-8", errors="replace")
        stderr_text = stderr_bytes.decode("utf-8", errors="replace")
        returncode = proc.returncode if proc.returncode is not None else -1
        return returncode, stdout_text, stderr_text

    def read_pending_pipeline(self) -> list[ScannedPosting]:
        """Return the unchecked `- [ ] url | company | title | ...` lines of data/pipeline.md."""
        pipeline_md = self.settings.career_ops_dir / "data" / "pipeline.md"
        if not pipeline_md.is_file():
            return []
        postings: list[ScannedPosting] = []
        with pipeline_md.open(encoding="utf-8", errors="replace") as fh:
            for line in fh:
                if not line.lstrip().startswith("- [ ]"):
                    continue
                posting = _parse_pipeline_line(line.rstrip("\r\n"))
                if posting is not None:
                    postings.append(posting)
        return postings

    # A full scan reads 40+ boards and career-ops retries rate-limited Workday
    # boards in up to 3 delayed rounds, so 2 minutes routinely killed it mid-run.
    async def run_scan(self, timeout_seconds: float = 900.0) -> list[ScannedPosting]:
        """Run `node scan.mjs --json` in career_ops_dir and parse discovered postings."""
        returncode, stdout_text, stderr_text = await self._run_node_script(
            "scan.mjs",
            ["--json"],
            timeout_seconds=timeout_seconds,
        )
        postings, has_receipt, receipt = _parse_scan_output(
            stdout_text,
            self.settings.career_ops_dir,
        )

        if returncode == 0:
            return postings

        # scan.mjs --json exits 2 when any target fails, even if other targets succeeded.
        if returncode == 2 and has_receipt:
            scanned = int((receipt or {}).get("scanned") or 0)
            errors = (receipt or {}).get("errors") or []
            if postings or (scanned > 0 and len(errors) < scanned):
                return postings

        detail = stderr_text.strip() or stdout_text.strip() or f"exit code {returncode}"
        raise RuntimeError(f"scan.mjs failed (exit {returncode}): {detail}")

    def _fallback_result(self, diff_report: str) -> TailoredPdfResult:
        static_pdf = self.profile_store.resolve_resume_path(None)
        return TailoredPdfResult(
            pdf_path=static_pdf,
            used_fallback=True,
            fact_check_passed=False,
            diff_report=diff_report,
        )

    def _resolve_output_paths(
        self,
        job_id: str | int,
        company: str,
    ) -> tuple[Path, Path]:
        output_dir = (self.settings.career_ops_dir / "output").resolve()
        output_dir.mkdir(parents=True, exist_ok=True)
        safe_id = _sanitize_slug(job_id, "job")
        safe_company = _sanitize_slug(company, "company")
        stem = f"cv-{safe_id}-{safe_company}"
        html_path = (output_dir / f"{stem}.html").resolve()
        pdf_path = (output_dir / f"{stem}.pdf").resolve()
        if not html_path.is_relative_to(output_dir) or not pdf_path.is_relative_to(output_dir):
            raise ValueError("Resolved tailored CV path escaped career-ops output directory.")
        return html_path, pdf_path

    async def generate_tailored_pdf(
        self,
        job_id: str | int,
        company: str,
        jd_text: str,
        timeout_seconds: float = 120.0,
    ) -> TailoredPdfResult:
        """Tailor CV via local Ollama, verify facts via verify-cv-facts.mjs, and render PDF."""
        cv_md_path = self.settings.career_ops_dir / "cv.md"
        cv_text = cv_md_path.read_text(encoding="utf-8") if cv_md_path.is_file() else ""
        cv_parsed = _parse_cv_markdown(cv_text) if cv_text else {}
        profile = self.profile_store.load()
        profile_ctx = self.profile_store.to_llm_context()

        prompt = (
            f"Target Company: {company}\n\n"
            f"Job Description:\n{jd_text[:6000]}\n\n"
            f"Candidate Profile JSON:\n{json.dumps(profile_ctx, indent=2)}\n\n"
            f"Source cv.md:\n{cv_text}"
        )

        try:
            raw_patch = await self.llm_client.chat_json(
                prompt=prompt,
                system=_SYSTEM_TAILOR_PROMPT,
                model=self.settings.ollama_reasoning_model,
                schema_hint=_TAILOR_SCHEMA_HINT,
            )
            validated_patch = _TailorPatch.model_validate(raw_patch)
        except Exception as exc:
            logger.warning("LLM tailoring failed for job %s: %r", job_id, exc)
            return self._fallback_result(f"LLM tailoring failed: {exc}")

        patch = validated_patch.model_dump()
        html_path, pdf_path = self._resolve_output_paths(job_id, company)
        rendered_html = _render_tailored_html(profile, cv_parsed, patch)
        html_path.write_text(rendered_html, encoding="utf-8")

        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_seconds

        def _remaining() -> float:
            return max(1.0, deadline - loop.time())

        verify_args = [str(html_path)]
        if cv_md_path.is_file():
            verify_args.extend(["--source", str(cv_md_path)])

        try:
            verify_rc, verify_out, verify_err = await self._run_node_script(
                "verify-cv-facts.mjs",
                verify_args,
                timeout_seconds=_remaining(),
            )
        except TimeoutError as exc:
            return self._fallback_result(str(exc))
        except Exception as exc:
            return self._fallback_result(f"verify-cv-facts.mjs failed to launch: {exc}")

        if verify_rc != 0:
            report = "\n".join(part for part in [verify_err.strip(), verify_out.strip()] if part)
            return self._fallback_result(report or f"verify-cv-facts.mjs exited with {verify_rc}")

        # Remove any stale PDF so an overflow run that exits 0 without writing
        # <pdf_path> cannot masquerade as a freshly generated tailored CV.
        pdf_path.unlink(missing_ok=True)

        try:
            pdf_rc, pdf_out, pdf_err = await self._run_node_script(
                "generate-pdf.mjs",
                [str(html_path), str(pdf_path)],
                timeout_seconds=_remaining(),
            )
        except TimeoutError as exc:
            return self._fallback_result(str(exc))
        except Exception as exc:
            return self._fallback_result(f"generate-pdf.mjs failed to launch: {exc}")

        if pdf_rc != 0:
            report = "\n".join(part for part in [pdf_err.strip(), pdf_out.strip()] if part)
            return self._fallback_result(report or f"generate-pdf.mjs exited with {pdf_rc}")

        if not pdf_path.is_file():
            report = "\n".join(part for part in [pdf_err.strip(), pdf_out.strip()] if part)
            return self._fallback_result(
                report or f"generate-pdf.mjs exited 0 without producing PDF: {pdf_path.name}"
            )

        return TailoredPdfResult(
            pdf_path=pdf_path,
            used_fallback=False,
            fact_check_passed=True,
            diff_report=None,
        )

    def export_applications_ledger(
        self,
        jobs: list[Job],
        output_path: Path | None = None,
    ) -> Path:
        """Perform a deterministic one-way export of SQLite jobs to applications.md."""
        target = Path(output_path) if output_path else (self.settings.career_ops_dir / "applications.md")
        target.parent.mkdir(parents=True, exist_ok=True)

        sorted_jobs = sorted(
            jobs,
            key=lambda j: (
                _status_value(j.status),
                (j.created_at.isoformat() if j.created_at else ""),
                j.id or 0,
                (j.company or "").lower(),
                (j.title or "").lower(),
                j.url or "",
            ),
        )

        lines = [
            "# Applications Ledger",
            "",
            "| # | Date | Company | Role | Location | Score | Status | PDF | URL | Notes |",
            "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
        ]

        for idx, job in enumerate(sorted_jobs, start=1):
            dt = job.updated_at or job.created_at
            date_cell = dt.strftime("%Y-%m-%d") if dt else "—"
            score_cell = f"{job.fit_score}/100" if job.fit_score is not None else "—"
            pdf_cell = Path(job.resume_path).name if job.resume_path else "—"
            notes_raw = job.notes or job.dealbreaker_reason or ""
            row_cells = [
                str(job.id if job.id is not None else idx),
                date_cell,
                _sanitize_markdown_cell(job.company),
                _sanitize_markdown_cell(job.title),
                _sanitize_markdown_cell(job.location or "—"),
                score_cell,
                _sanitize_markdown_cell(_status_value(job.status)),
                _sanitize_markdown_cell(pdf_cell),
                _sanitize_markdown_cell(job.url),
                _sanitize_markdown_cell(notes_raw or "—"),
            ]
            lines.append("| " + " | ".join(row_cells) + " |")

        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return target
