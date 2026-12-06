from __future__ import annotations

import json
import logging
from contextlib import AsyncExitStack
from typing import Any

import httpx
from browser_use import ActionResult, Agent, Browser, ChatOpenAI, Controller
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, async_playwright
from pydantic import BaseModel

from app.config import Settings
from app.services.auto_apply.guardrails import is_submit_control

logger = logging.getLogger(__name__)

_SECRET_KEY_TOKENS = (
    "password",
    "passwd",
    "passphrase",
    "secret",
    "token",
    "api_key",
    "credential",
    "private_key",
)


class SubmitGuardrailTriggered(Exception):
    """Raised whenever Tier 2 or the DOM layer blocks a final Submit click."""

    def __init__(
        self,
        control_label: str,
        automation_id: str | None = None,
        step_name: str | None = None,
    ) -> None:
        self.control_label = control_label
        self.automation_id = automation_id
        self.step_name = step_name
        super().__init__(
            f"Submit guardrail blocked click on {control_label!r} "
            f"(automation_id={automation_id!r}, step_name={step_name!r})"
        )


class Tier2Result(BaseModel):
    """Structured outcome from Tier 2 browser-use fallback execution."""

    completed: bool = False
    guardrail_triggered: bool = False
    guardrail_label: str | None = None
    actions_taken: int = 0
    summary: str = ""


def sanitize_for_llm(obj: Any) -> Any:
    """Recursively strip any secret/credential keys before building an LLM prompt."""
    if isinstance(obj, dict):
        return {
            k: sanitize_for_llm(v)
            for k, v in obj.items()
            if not any(tok in str(k).lower() for tok in _SECRET_KEY_TOKENS)
        }
    if isinstance(obj, list):
        return [sanitize_for_llm(item) for item in obj]
    return obj


def assert_click_allowed(
    label: str,
    automation_id: str | None = None,
    step_name: str | None = None,
    control_type: str | None = None,
) -> None:
    """Block any Submit control click in code and raise SubmitGuardrailTriggered."""
    if is_submit_control(
        label=label,
        automation_id=automation_id,
        step_name=step_name,
        control_type=control_type,
    ):
        raise SubmitGuardrailTriggered(
            control_label=label,
            automation_id=automation_id,
            step_name=step_name,
        )


class GuardedController(Controller):
    """browser-use Controller with code-enforced Submit click blocking."""

    def __init__(self) -> None:
        super().__init__()
        self._register_guarded_actions()

    def assert_click_allowed(
        self,
        label: str,
        automation_id: str | None = None,
        step_name: str | None = None,
        control_type: str | None = None,
    ) -> None:
        assert_click_allowed(
            label=label,
            automation_id=automation_id,
            step_name=step_name,
            control_type=control_type,
        )

    def _guarded_click_result(
        self,
        label: str,
        automation_id: str | None = None,
        step_name: str | None = None,
        control_type: str | None = None,
    ) -> ActionResult:
        self.assert_click_allowed(
            label=label,
            automation_id=automation_id,
            step_name=step_name,
            control_type=control_type,
        )
        return ActionResult(
            extracted_content=f"Click allowed for non-submit control: {label}"
        )

    def _register_guarded_actions(self) -> None:
        @self.action(
            "Verify and click a non-submit button or form control; hard-blocked for Submit controls."
        )
        async def guarded_click(
            label: str,
            automation_id: str | None = None,
            step_name: str | None = None,
            control_type: str | None = None,
        ) -> ActionResult:
            return self._guarded_click_result(
                label=label,
                automation_id=automation_id,
                step_name=step_name,
                control_type=control_type,
            )

        @self.action(
            "Check if clicking an element is allowed before interacting; hard-blocked for Submit controls."
        )
        async def click_element(
            label: str,
            automation_id: str | None = None,
            step_name: str | None = None,
            control_type: str | None = None,
        ) -> ActionResult:
            return self._guarded_click_result(
                label=label,
                automation_id=automation_id,
                step_name=step_name,
                control_type=control_type,
            )


_DOM_SUBMIT_GUARD_JS = """
() => {
  if (window.__wpSubmitGuardInstalled) return;
  window.__wpSubmitGuardInstalled = true;
  window.__wpSubmitGuardBlocked = null;

  const submitPatterns = [
    /\\bsubmit\\b/,
    /\\bapply\\s+now\\b/,
    /\\bsend\\s+application\\b/,
    /\\bconfirm\\s+submission\\b/,
    /\\bsubmit\\s+application\\b/,
    /\\bcomplete\\s+application\\b/,
    /\\bfinish\\s+and\\s+submit\\b/,
    /\\bfinalize\\s+application\\b/,
  ];
  const nonFinalLabels = new Set([
    'next',
    'next step',
    'continue',
    'save and continue',
    'save & continue',
    'save and next',
    'proceed',
    'back',
    'previous',
    'prev',
    'sign in',
    'log in',
    'login',
  ]);
  const reviewTokens = ['review', 'summary', 'confirm submission'];

  const norm = (s) => (s || '').trim().toLowerCase().replace(/\\s+/g, ' ');

  const detectStepName = () => {
    if (window.__wpStepName) return String(window.__wpStepName);
    const candidates = document.querySelectorAll(
      '[data-automation-id="stepTitle"], [data-automation-id="step-title"], [data-automation-id="progressBarActiveStep"], h1, h2'
    );
    for (const el of candidates) {
      const txt = (el.textContent || '').trim();
      if (txt) return txt;
    }
    return '';
  };

  const isSubmitControlJS = (label, autoId, stepName, controlType) => {
    const nLabel = norm(label);
    const nAutoId = (autoId || '').trim().toLowerCase();
    const nStep = norm(stepName);
    const nType = (controlType || '').trim().toLowerCase();
    const isReview = reviewTokens.some((tok) => nStep.includes(tok));

    if (submitPatterns.some((re) => re.test(nLabel))) return true;
    if (nAutoId === 'bottom-navigation-next-button') return isReview;
    if (nType === 'submit') {
      if (isReview) return true;
      return !nonFinalLabels.has(nLabel);
    }
    return false;
  };

  const readLabel = (el) => {
    if (!el) return '';
    return (
      el.innerText ||
      el.textContent ||
      el.value ||
      el.getAttribute('aria-label') ||
      el.getAttribute('title') ||
      ''
    ).trim();
  };

  document.addEventListener(
    'click',
    (event) => {
      const target = event.target && event.target.closest
        ? event.target.closest('button, input[type="submit"], input[type="button"], a, [role="button"]')
        : null;
      if (!target) return;
      const label = readLabel(target);
      const autoId = target.getAttribute('data-automation-id') || null;
      const stepName = detectStepName() || null;
      const controlType = (target.getAttribute('type') || target.tagName || '').toLowerCase();

      if (isSubmitControlJS(label, autoId, stepName, controlType)) {
        event.preventDefault();
        event.stopPropagation();
        event.stopImmediatePropagation();
        window.__wpSubmitGuardBlocked = {
          control_label: label || 'Submit',
          automation_id: autoId,
          step_name: stepName,
        };
      }
    },
    true
  );

  document.addEventListener(
    'submit',
    (event) => {
      const submitter = event.submitter || null;
      const label = submitter ? readLabel(submitter) : 'Submit';
      const autoId = submitter ? (submitter.getAttribute('data-automation-id') || null) : null;
      const stepName = detectStepName() || null;
      const controlType = submitter
        ? (submitter.getAttribute('type') || 'submit').toLowerCase()
        : 'submit';

      if (isSubmitControlJS(label, autoId, stepName, controlType)) {
        event.preventDefault();
        event.stopPropagation();
        event.stopImmediatePropagation();
        if (!window.__wpSubmitGuardBlocked) {
          window.__wpSubmitGuardBlocked = {
            control_label: label || 'Submit',
            automation_id: autoId,
            step_name: stepName,
          };
        }
      }
    },
    true
  );
}
"""


async def install_dom_submit_guard(page: Page, step_name: str = "") -> None:
    """Install a capture-phase DOM click and form-submit guard on page and frames."""
    if step_name:
        await page.add_init_script(f"window.__wpStepName = {json.dumps(step_name)};")
    await page.add_init_script(f"({_DOM_SUBMIT_GUARD_JS})();")

    targets = [page, *[f for f in page.frames if f != page.main_frame]]
    for target in targets:
        try:
            if step_name:
                await target.evaluate(
                    "(name) => { window.__wpStepName = name; }", step_name
                )
            await target.evaluate(_DOM_SUBMIT_GUARD_JS)
        except PlaywrightError:
            continue


async def check_dom_guard_triggered(page: Page) -> None:
    """Raise SubmitGuardrailTriggered if the DOM-layer guard blocked a Submit attempt."""
    targets = [page, *[f for f in page.frames if f != page.main_frame]]
    for target in targets:
        try:
            blocked = await target.evaluate("() => window.__wpSubmitGuardBlocked || null")
        except PlaywrightError:
            continue
        if isinstance(blocked, dict) and blocked.get("control_label"):
            raise SubmitGuardrailTriggered(
                control_label=str(blocked["control_label"]),
                automation_id=blocked.get("automation_id"),
                step_name=blocked.get("step_name"),
            )


async def guarded_dom_click(page: Page, selector: str, step_name: str = "") -> None:
    """Inspect a target control, block Submit controls before clicking, and verify DOM guard."""
    await install_dom_submit_guard(page, step_name=step_name)
    locator = page.locator(selector).first
    meta = await locator.evaluate(
        """(el) => ({
            label: (el.innerText || el.textContent || el.value || el.getAttribute('aria-label') || '').trim(),
            automation_id: el.getAttribute('data-automation-id') || null,
            control_type: (el.getAttribute('type') || el.tagName || '').toLowerCase()
        })"""
    )
    assert_click_allowed(
        label=str(meta.get("label") or ""),
        automation_id=meta.get("automation_id"),
        step_name=step_name or None,
        control_type=meta.get("control_type"),
    )
    await locator.click()
    await check_dom_guard_triggered(page)


async def _is_cdp_reachable(cdp_url: str) -> bool:
    try:
        async with httpx.AsyncClient(timeout=0.5, trust_env=False) as client:
            resp = await client.get(f"{cdp_url.rstrip('/')}/json/version")
            return resp.status_code == 200
    except (httpx.HTTPError, OSError, ValueError):
        return False


class Tier2BrowserUseRunner:
    """browser-use==1.0.9 local Ollama fallback runner with Submit guardrails."""

    def __init__(self, settings: Settings) -> None:
        Settings.validate_loopback_ollama_url(settings.ollama_base_url)
        self.settings = settings

    def build_guarded_controller(self) -> GuardedController:
        """Create a guarded browser-use Controller blocking Submit controls."""
        return GuardedController()

    def build_task_prompt(
        self,
        remaining_fields: list[dict[str, Any]],
        profile_context: dict[str, Any],
        learned_answers: dict[str, str],
        drafted_answers: list[dict[str, Any]],
    ) -> str:
        """Build a secret-free prompt for Tier 2 screening/unknown field completion."""
        safe_fields = sanitize_for_llm(remaining_fields)
        safe_profile = sanitize_for_llm(profile_context)
        safe_learned = sanitize_for_llm(learned_answers)
        safe_drafted = sanitize_for_llm(drafted_answers)

        return (
            "Complete ONLY the remaining required job application form fields on the currently open browser tab.\n"
            "Strict safety rules:\n"
            "1. Never click any final submission button (Submit, Submit Application, Apply Now, Send Application, Confirm Submission, Complete Application, or the final Review Next button).\n"
            "2. Stop once all remaining fields are filled or when the Review step is reached.\n"
            "3. Never attempt to solve or bypass CAPTCHA, OTP, MFA, or login gates.\n"
            "4. Use only the sanitized candidate context, learned answers, and drafted answers below.\n\n"
            f"Remaining fields:\n{json.dumps(safe_fields, indent=2)}\n\n"
            f"Candidate profile context:\n{json.dumps(safe_profile, indent=2)}\n\n"
            f"Learned answers:\n{json.dumps(safe_learned, indent=2)}\n\n"
            f"Drafted answers:\n{json.dumps(safe_drafted, indent=2)}\n"
        )

    async def run(
        self,
        cdp_url: str,
        remaining_fields: list[dict[str, Any]],
        profile_context: dict[str, Any],
        learned_answers: dict[str, str],
        drafted_answers: list[dict[str, Any]],
    ) -> Tier2Result:
        """Attach to existing Chromium via CDP and fill remaining fields with qwen3:8b."""
        Settings.validate_loopback_ollama_url(self.settings.ollama_base_url)
        task_prompt = self.build_task_prompt(
            remaining_fields=remaining_fields,
            profile_context=profile_context,
            learned_answers=learned_answers,
            drafted_answers=drafted_answers,
        )

        llm = ChatOpenAI(
            model=self.settings.ollama_agent_model,
            base_url=f"{self.settings.ollama_base_url}/v1",
            api_key="ollama",
            temperature=0.0,
        )
        browser = Browser(cdp_url=cdp_url, keep_alive=True)
        controller = self.build_guarded_controller()
        agent = Agent(
            task=task_prompt,
            llm=llm,
            browser=browser,
            controller=controller,
            use_vision=False,
            judge=False,
        )

        attached_pages: list[Page] = []
        async with AsyncExitStack() as stack:
            if await _is_cdp_reachable(cdp_url):
                try:
                    pw = await stack.enter_async_context(async_playwright())
                    pw_browser = await pw.chromium.connect_over_cdp(cdp_url)

                    async def _disconnect_pw() -> None:
                        try:
                            await pw_browser.close()
                        except (PlaywrightError, OSError):
                            pass

                    stack.push_async_callback(_disconnect_pw)
                    for ctx in pw_browser.contexts:
                        for pg in ctx.pages:
                            if not pg.is_closed():
                                await install_dom_submit_guard(pg)
                                attached_pages.append(pg)
                except (PlaywrightError, OSError, TimeoutError) as exc:
                    logger.debug("Skipping live DOM guard attachment: %s", exc)

            history = await agent.run(max_steps=15)

            for pg in attached_pages:
                if not pg.is_closed():
                    await check_dom_guard_triggered(pg)

        steps = getattr(history, "steps", 0) or 0
        final_fn = getattr(history, "final_result", None)
        summary = final_fn() if callable(final_fn) else getattr(history, "text", "")
        return Tier2Result(
            completed=True,
            guardrail_triggered=False,
            actions_taken=int(steps),
            summary=str(summary or ""),
        )
