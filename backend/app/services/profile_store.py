import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.config import settings

APP_DIR = Path(__file__).resolve().parents[1]
DEFAULT_PROFILE_PATH = APP_DIR / "data" / "profile.local.json"
DEFAULT_EXAMPLE_PATH = APP_DIR / "data" / "profile.example.json"

_SECRET_KEY_TOKENS = ("password", "secret", "token", "api_key", "credential", "private_key")
_CLOUD_PII_REDACT_KEYS = frozenset({
    "email",
    "phone",
    "address",
    "street_address",
    "postal_code",
    "zip_code",
    "eeo_disclosures",
    "gender",
    "ethnicity",
    "veteran_status",
    "disability_status",
})


def _strip_secret_keys(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {
            k: _strip_secret_keys(v)
            for k, v in obj.items()
            if not any(tok in str(k).lower() for tok in _SECRET_KEY_TOKENS)
        }
    if isinstance(obj, list):
        return [_strip_secret_keys(item) for item in obj]
    return obj


# Public name for other services (gatekeeper, API) that must sanitize profile dicts.
strip_secret_keys = _strip_secret_keys


class CandidateProfile(BaseModel):
    """Structured candidate identity, compliance, EEO, and technical profile."""

    # PII & Contact
    full_name: str = "Alex"
    first_name: str = "Alex"
    last_name: str = ""
    email: str = "candidate@example.com"
    phone: str = "+1-000-000-0000"
    address: str = ""
    city: str = "Waterloo"
    province_state: str = "ON"
    postal_code: str = ""
    country: str = "Canada"
    location: str = "Waterloo, ON, Canada"
    linkedin_url: str = ""
    github_url: str = "https://github.com/alex-example"
    portfolio_url: str = "https://alex-example.dev"

    # Education
    university: str = ""
    degree: str = "B.Eng. Computer Engineering"
    major: str = "Computer Engineering"
    graduation_date: str = "2028-05"
    gpa: str = ""
    current_year_of_study: str = "3rd Year"
    # Picks the major option on multiple-choice forms (phrases, best match wins).
    field_keywords: list[str] = Field(
        default_factory=lambda: [
            "computer engineering", "electrical", "electronics", "embedded", "hardware",
        ]
    )
    willing_to_relocate: bool = True

    # Citizenship, Work Authorization, J-1 / Co-op & Sponsorship
    citizenships: list[str] = Field(default_factory=lambda: ["Canada"])
    work_authorization_canada: bool = True
    work_authorization_us: bool = False
    authorized_countries: list[str] = Field(default_factory=lambda: ["Canada"])
    j1_eligible: bool = True
    enrolled_in_coop: bool = True
    available_terms: list[str] = Field(
        default_factory=lambda: [
            "Summer 2027 (May-Aug)",
            "Winter/Spring 2027 (Jan-May)",
        ]
    )
    preferred_term_lengths_months: list[int] = Field(default_factory=lambda: [4, 8])
    requires_sponsorship_canada: bool = False
    requires_sponsorship_us: bool = True
    requires_sponsorship: bool = False
    # Set per job at fill time (US / Canada), never saved.
    job_country: str | None = Field(default=None, exclude=True)

    # EEO Disclosures
    gender: str = "Prefer not to say"
    ethnicity: str = "Prefer not to say"
    veteran_status: str = "I am not a protected veteran"
    disability_status: str = "I do not wish to answer"
    eeo_disclosures: dict[str, str] = Field(
        default_factory=lambda: {
            "lgbtq": "Prefer not to say",
            "indigenous": "Prefer not to say",
        }
    )

    # Technical Profile & Resume
    headline: str = (
        "Bare-metal C/C++ firmware, STM32/FreeRTOS systems, "
        "custom Altium PCB design, and FPGA/Verilog"
    )
    target_roles: list[str] = Field(
        default_factory=lambda: [
            "Firmware Engineering Intern / Co-op",
            "Embedded Systems Engineering Intern / Co-op",
            "Silicon / Post-Silicon Validation Intern / Co-op",
            "Hardware / PCB Design Engineering Intern / Co-op",
        ]
    )
    # Current / most recent job, for "Employment" sections of application forms.
    current_employer: str = ""
    current_job_title: str = ""
    current_job_start: str = ""  # YYYY-MM
    currently_employed: bool = False
    current_job_description: str = ""
    education_start: str = ""  # YYYY or YYYY-MM; empty = graduation year minus 4
    languages: str = "English"  # comma-separated, first = main language
    core_stack: list[str] = Field(
        default_factory=lambda: [
            "Bare-metal C/C++ (register-level, no HAL)",
            "STM32 (Cortex-M4)",
            "FreeRTOS",
            "DMA",
            "FatFS",
            "I2C/SPI/UART/ADC",
            "ESP32",
            "Verilog/FPGA (Quartus, DE10)",
            "Altium Designer",
            "KiCad",
            "OTA Bootloaders",
            "Go",
            "Python",
            "Logic Analyzers",
        ]
    )
    flagship_artifacts: list[dict[str, str]] = Field(
        default_factory=lambda: [
            {
                "name": "Secure Dual-A/B OTA Firmware Bootloader (STM32)",
                "url": "https://github.com/alex-example",
                "summary": (
                    "VTOR relocation, CRC32 integrity verification, Go chunked "
                    "signing server, and Python fault-injection test suite"
                ),
            },
            {
                "name": "Bare-Metal STM32 IMU Data Logger + Custom Altium PCB Shield",
                "url": "https://alex-example.dev",
                "summary": (
                    "FreeRTOS, DMA, FatFS, SD power-cycling recovery, "
                    "<0.06% clock drift calibration"
                ),
            },
        ]
    )
    default_resume_filename: str | None = None


class ProfileStore:
    """Loads/saves CandidateProfile JSON and safely resolves single-column PDFs."""

    def __init__(
        self,
        profile_path: Path | None = None,
        example_path: Path | None = None,
        resumes_dir: Path | None = None,
    ) -> None:
        self.profile_path = Path(profile_path) if profile_path else DEFAULT_PROFILE_PATH
        self.example_path = Path(example_path) if example_path else DEFAULT_EXAMPLE_PATH
        self.resumes_dir = Path(resumes_dir) if resumes_dir else settings.resumes_dir

    def load(self) -> CandidateProfile:
        """Load profile.local.json, falling back to profile.example.json or defaults."""
        if self.profile_path.exists():
            return CandidateProfile.model_validate_json(
                self.profile_path.read_text(encoding="utf-8")
            )
        if self.example_path.exists():
            return CandidateProfile.model_validate_json(
                self.example_path.read_text(encoding="utf-8")
            )
        return CandidateProfile()

    def save(self, profile: CandidateProfile) -> None:
        """Atomically persist CandidateProfile to profile.local.json."""
        self.profile_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.profile_path.with_suffix(".json.tmp")
        tmp_path.write_text(
            profile.model_dump_json(indent=2),
            encoding="utf-8",
        )
        os.replace(tmp_path, self.profile_path)

    @staticmethod
    def _assert_is_pdf_file(path: Path) -> None:
        if path.suffix.lower() != ".pdf":
            raise ValueError(f"Invalid resume file '{path.name}': only .pdf files are allowed.")
        if path.is_file() and path.stat().st_size > 0:
            with path.open("rb") as fh:
                header = fh.read(5)
            if header != b"%PDF-":
                raise ValueError(
                    f"Invalid resume file '{path.name}': missing %PDF- header."
                )

    def _validate_resume_candidate(self, base_dir: Path, filename: str) -> Path:
        candidate = Path(filename)
        if candidate.is_absolute() or ".." in candidate.parts:
            raise ValueError(
                f"Invalid resume path '{filename}': path traversal is disallowed."
            )
        resolved = (base_dir / candidate).resolve()
        if not resolved.is_relative_to(base_dir) or resolved == base_dir:
            raise ValueError(
                f"Invalid resume path '{filename}': must reside inside resumes directory."
            )
        if resolved.suffix.lower() != ".pdf":
            raise ValueError(
                f"Invalid resume file '{filename}': only .pdf files are allowed."
            )
        return resolved

    def list_resumes(self) -> list[str]:
        """List valid .pdf files inside resumes_dir as relative POSIX paths."""
        base_dir = self.resumes_dir.resolve()
        if not base_dir.is_dir():
            return []
        found: list[str] = []
        for path in sorted(base_dir.rglob("*.pdf")):
            if not path.is_file():
                continue
            try:
                self._assert_is_pdf_file(path)
            except ValueError:
                continue
            found.append(path.resolve().relative_to(base_dir).as_posix())
        return sorted(found, key=str.lower)

    def resolve_resume_path(self, preferred: str | None = None) -> Path:
        """Resolve a verified single-column PDF inside resumes_dir without traversal."""
        base_dir = self.resumes_dir.resolve()
        if not base_dir.exists():
            raise FileNotFoundError(f"Resumes directory does not exist: {base_dir}")

        if preferred:
            resolved = self._validate_resume_candidate(base_dir, preferred)
            if not resolved.is_file():
                raise FileNotFoundError(f"Preferred resume not found: {resolved}")
            self._assert_is_pdf_file(resolved)
            return resolved

        profile = self.load()
        if profile.default_resume_filename:
            resolved = self._validate_resume_candidate(
                base_dir, profile.default_resume_filename
            )
            if not resolved.is_file():
                raise FileNotFoundError(
                    f"Configured default resume not found: {resolved}"
                )
            self._assert_is_pdf_file(resolved)
            return resolved

        pdfs = sorted(p.resolve() for p in base_dir.glob("*.pdf") if p.is_file())
        if not pdfs:
            raise FileNotFoundError(f"No PDF resume found in {base_dir}")
        self._assert_is_pdf_file(pdfs[0])
        return pdfs[0]

    def to_llm_context(self) -> dict[str, Any]:
        """Return sanitized candidate profile context safe for local LLM prompts."""
        raw = self.load().model_dump(mode="json")
        if raw.get("phone"):
            raw["phone"] = phone_digits(str(raw["phone"]))  # forms want 4165550123
        return _strip_secret_keys(raw)

    def to_cloud_llm_context(self) -> dict[str, Any]:
        """Return PII/EEO-redacted profile context for optional cloud LLM tiers."""
        ctx = self.to_llm_context()
        return {k: v for k, v in ctx.items() if k not in _CLOUD_PII_REDACT_KEYS}


def phone_digits(phone: str) -> str:
    """Phone as plain digits, no country code for North America:
    "+1-416-555-0123" -> "4165550123". Other numbers keep all their digits."""
    digits = "".join(ch for ch in (phone or "") if ch.isdigit())
    if len(digits) == 11 and digits.startswith("1"):
        digits = digits[1:]
    return digits
