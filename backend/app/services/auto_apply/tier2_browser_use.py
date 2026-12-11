from __future__ import annotations

import asyncio
import json
import logging
import re
from contextlib import AsyncExitStack
from typing import Any

import httpx
from browser_use import ActionResult, Agent, Browser, ChatGoogle, ChatOpenAI, Controller
from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, async_playwright
from pydantic import BaseModel

from app.config import Settings
from app.services.auto_apply.guardrails import is_entry_apply_control, is_submit_control
from app.services.auto_apply.page_picker import page_target_id, pick_work_page_sync
from app.services.auto_apply.frames import readable_frames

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
    final_url: str | None = None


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

    def __init__(self, allow_entry_apply: bool = False) -> None:
        super().__init__()
        # Navigator mode: "Apply now" may be pressed to OPEN a form; the DOM
        # guard still blocks it on any page that already shows form fields.
        self.allow_entry_apply = allow_entry_apply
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
        if self.allow_entry_apply and is_entry_apply_control(
            label, page_has_form_fields=False, step_name=step_name
        ):
            return ActionResult(
                extracted_content=f"Click allowed to open the application: {label}"
            )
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
  window.__wpSubmitGuardActive = true;
  if (typeof window.__wpSubmitGuardBlocked === 'undefined') {
    window.__wpSubmitGuardBlocked = null;
  }

  if (window.__wpSubmitGuardClickListener && window.__wpSubmitGuardSubmitListener) {
    window.removeEventListener('click', window.__wpSubmitGuardClickListener, true);
    window.removeEventListener('submit', window.__wpSubmitGuardSubmitListener, true);
    window.addEventListener('click', window.__wpSubmitGuardClickListener, true);
    window.addEventListener('submit', window.__wpSubmitGuardSubmitListener, true);
    window.__wpSubmitGuardInstalled = true;
    return;
  }

  window.__wpSubmitGuardInstalled = true;

  const submitPatterns = [
    /\\bsubmit\\b/,
    /\\bapply\\s+now\\b/,
    /\\bsend\\s+application\\b/,
    /\\bconfirm\\s+submission\\b/,
    /\\bsubmit\\s+application\\b/,
    /\\bcomplete\\s+application\\b/,
    /\\bfinish\\s+and\\s+submit\\b/,
    /\\bfinalize\\s+application\\b/,
    /\\bconfirm\\s*(?:&|and)\\s*apply\\b/,
    /\\bsoumettre\\b/,
    /\\bpostuler\\b/,
    /\\benvoyer\\s+la\\s+candidature\\b/,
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
    'create account',
    'create an account',
    'sign up',
    'register',
    'join',
    'verify',
    'save',
    'get started',
  ]);
  const finalishRe = /\\b(apply|send|finish|finali[sz]e|confirm|complete|done|submit|agree\\s+and)\\b/;
  const reviewTokens = ['review', 'summary', 'confirm submission'];

  const norm = (s) => (s || '').trim().toLowerCase().replace(/\\s+/g, ' ');

  const detectStepName = () => {
    if (window.__wpStepName) return String(window.__wpStepName);
    const prioritySelectors = [
      '[data-automation-id="stepTitle"]',
      '[data-automation-id="step-title"]',
      '[data-automation-id="progressBarActiveStep"]',
    ];
    for (const sel of prioritySelectors) {
      for (const el of document.querySelectorAll(sel)) {
        const txt = (el.textContent || '').trim();
        if (txt) return txt;
      }
    }
    const headings = Array.from(document.querySelectorAll('h1, h2'))
      .map((el) => (el.textContent || '').trim())
      .filter(Boolean);
    const reviewHeading = headings.find((txt) => {
      const lower = norm(txt);
      return reviewTokens.some((tok) => lower.includes(tok));
    });
    if (reviewHeading) return reviewHeading;
    return headings[0] || '';
  };

  // "Apply now" on a job description only OPENS the form. Mirrors
  // guardrails.is_entry_apply_control: allowed only when the page has no
  // application fields and is not a review step.
  const entryApplyRe = /^(apply|apply now|apply online|apply here|apply today|apply for (this|the) (job|position|role|opportunity)|apply to (this|the) (job|position|role)|apply for job|start (your |my )?application|begin (your )?application|apply with (your )?(resume|cv)|i'?m interested|apply manually)$/;
  const isFieldVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    if (el.offsetParent === null && style.position !== 'fixed') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const pageHasFormFields = () => {
    let count = 0;
    for (const el of document.querySelectorAll('input, select, textarea')) {
      if (el.disabled) continue;
      const tag = el.tagName.toLowerCase();
      const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : tag;
      if (['hidden', 'submit', 'button', 'reset', 'image', 'search', 'password'].includes(type)) continue;
      if (type === 'file' || tag === 'textarea') return true;
      if (!isFieldVisible(el)) continue;
      if (el.closest('header, nav, footer, [role="search"], [role="navigation"], [role="banner"]')) continue;
      const hint = [el.name, el.id, el.placeholder, el.getAttribute('aria-label') || ''].join(' ').toLowerCase();
      if (/(search|keyword|query|filter|newsletter|subscribe)/.test(hint)) continue;
      count += 1;
    }
    return count >= 1;
  };
  const pageLooksLikeReview = () => {
    const txt = Array.from(document.querySelectorAll('h1, h2, h3, legend, [aria-current="step"]'))
      .map((n) => norm(n.textContent)).join(' | ');
    return /(review (your|my|and|&)|^review$|\\| review|review \\||application summary|confirm (your )?submission)/.test(txt);
  };
  const iconWords = new Set(['description', 'assignment', 'list_alt', 'edit_note', 'launch', 'open_in_new',
    'arrow_forward', 'arrow_right', 'chevron_right', 'work', 'work_outline', 'how_to_reg', 'article',
    'note_add', 'post_add', 'add', 'east']);
  const isEntryApplyJS = (label) => {
    const l = norm(label).replace(/’/g, "'").replace(/[\\s>›→]+$/, '');
    const words = l.split(' ');
    for (let i = 0; i < 2 && words.length > 1 && (words[0].includes('_') || iconWords.has(words[0])); i++) words.shift();
    const stripped = words.join(' ');
    return entryApplyRe.test(stripped) && !pageHasFormFields() && !pageLooksLikeReview();
  };

  const isSubmitControlJS = (label, autoId, stepName, controlType) => {
    const allowEntry = Boolean(window.__wpAllowEntryApply);
    if (allowEntry && isEntryApplyJS(label)) return false;
    const nLabel = norm(label);
    // Signing in / creating an account / Google sign-in send no application.
    if (/^(?:create (?:an )?account|(?:sign|log) ?in|login|sign ?up|register|(?:sign in|continue) with email)$/.test(nLabel)) return false;
    if (/^(?:(?:sign|log) ?in|login|continue|sign ?up|register|create (?:an )?account)? ?(?:with|using|via) google$/.test(nLabel)) return false;
    const nAutoId = (autoId || '').trim().toLowerCase();
    const nStep = norm(stepName);
    const nType = (controlType || '').trim().toLowerCase();
    const isReview = reviewTokens.some((tok) => nStep.includes(tok));

    if (submitPatterns.some((re) => re.test(nLabel))) return true;
    if (nAutoId === 'bottom-navigation-next-button') return isReview;
    if (nType === 'submit') {
      if (isReview) return true;
      // Only a final-sounding label is the Submit; Create Account / Sign In /
      // Next / Save and Continue are never blocked.
      return !nonFinalLabels.has(nLabel) && finalishRe.test(nLabel);
    }
    return false;
  };

  const readLabel = (el) => {
    if (!el) return '';
    // Visible words only: drop icon glyphs / icon-font ligatures ("list_alt").
    const clone = el.cloneNode(true);
    clone.querySelectorAll('svg, i, img, [aria-hidden="true"], .material-icons, .material-icons-outlined, .material-symbols-outlined, [class*="icon" i]')
      .forEach((n) => n.remove());
    const words = (clone.textContent || '').replace(/\\s+/g, ' ').trim();
    return (
      words ||
      el.innerText ||
      el.textContent ||
      el.value ||
      el.getAttribute('aria-label') ||
      el.getAttribute('title') ||
      ''
    ).trim();
  };

  const findClickableInPath = (event) => {
    const selector = 'button, input[type="submit"], input[type="button"], a, [role="button"]';
    if (typeof event.composedPath === 'function') {
      for (const node of event.composedPath()) {
        if (node && node.matches && node.matches(selector)) {
          return node;
        }
      }
    }
    return event.target && event.target.closest ? event.target.closest(selector) : null;
  };

  const onClickCapture = (event) => {
    if (!window.__wpSubmitGuardActive) return;
    const target = findClickableInPath(event);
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
  };

  const onSubmitCapture = (event) => {
    if (!window.__wpSubmitGuardActive) return;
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
  };

  window.__wpSubmitGuardClickListener = onClickCapture;
  window.__wpSubmitGuardSubmitListener = onSubmitCapture;
  window.addEventListener('click', onClickCapture, true);
  window.addEventListener('submit', onSubmitCapture, true);
  if (!window.__wpOrigFormSubmit && typeof HTMLFormElement !== 'undefined') {
    window.__wpOrigFormSubmit = HTMLFormElement.prototype.submit;
    HTMLFormElement.prototype.submit = function guardedFormSubmit() {
      if (window.__wpSubmitGuardActive) {
        const stepName = detectStepName() || null;
        window.__wpSubmitGuardBlocked = {
          control_label: 'Submit',
          automation_id: null,
          step_name: stepName,
        };
        return;
      }
      return window.__wpOrigFormSubmit.apply(this, arguments);
    };
  }
  if (!window.__wpOrigFormRequestSubmit && typeof HTMLFormElement !== 'undefined' && HTMLFormElement.prototype.requestSubmit) {
    window.__wpOrigFormRequestSubmit = HTMLFormElement.prototype.requestSubmit;
    HTMLFormElement.prototype.requestSubmit = function guardedFormRequestSubmit(submitter) {
      if (window.__wpSubmitGuardActive) {
        const label = submitter ? readLabel(submitter) : 'Submit';
        const autoId = submitter && submitter.getAttribute ? (submitter.getAttribute('data-automation-id') || null) : null;
        const stepName = detectStepName() || null;
        const controlType = submitter && submitter.getAttribute ? (submitter.getAttribute('type') || 'submit').toLowerCase() : 'submit';
        if (isSubmitControlJS(label, autoId, stepName, controlType)) {
          window.__wpSubmitGuardBlocked = {
            control_label: label || 'Submit',
            automation_id: autoId,
            step_name: stepName,
          };
          return;
        }
      }
      return window.__wpOrigFormRequestSubmit.apply(this, arguments);
    };
  }
}
"""


_REMOVE_DOM_SUBMIT_GUARD_JS = """
() => {
  window.__wpSubmitGuardActive = false;
  if (window.__wpSubmitGuardClickListener) {
    window.removeEventListener('click', window.__wpSubmitGuardClickListener, true);
    window.__wpSubmitGuardClickListener = null;
  }
  if (window.__wpSubmitGuardSubmitListener) {
    window.removeEventListener('submit', window.__wpSubmitGuardSubmitListener, true);
    window.__wpSubmitGuardSubmitListener = null;
  }
  if (window.__wpOrigFormSubmit && typeof HTMLFormElement !== 'undefined') {
    HTMLFormElement.prototype.submit = window.__wpOrigFormSubmit;
    window.__wpOrigFormSubmit = null;
  }
  if (window.__wpOrigFormRequestSubmit && typeof HTMLFormElement !== 'undefined') {
    HTMLFormElement.prototype.requestSubmit = window.__wpOrigFormRequestSubmit;
    window.__wpOrigFormRequestSubmit = null;
  }
  window.__wpSubmitGuardInstalled = false;
  window.__wpSubmitGuardBlocked = null;
}
"""


async def install_dom_submit_guard(
    page: Page,
    step_name: str = "",
    *,
    add_init: bool = True,
    allow_entry_apply: bool = True,
) -> None:
    """Install a capture-phase DOM click and form-submit guard on page and frames."""
    if add_init:
        await page.add_init_script(f"window.__wpAllowEntryApply = {json.dumps(bool(allow_entry_apply))};")
        if step_name:
            await page.add_init_script(f"window.__wpStepName = {json.dumps(step_name)};")
        await page.add_init_script(f"({_DOM_SUBMIT_GUARD_JS})();")

    targets = [page, *[f for f in readable_frames(page) if f != page.main_frame]]
    for target in targets:
        try:
            await target.evaluate(
                "(allow) => { window.__wpAllowEntryApply = Boolean(allow); }",
                bool(allow_entry_apply),
            )
            if step_name:
                await target.evaluate(
                    "(name) => { window.__wpStepName = name; }", step_name
                )
            await target.evaluate(_DOM_SUBMIT_GUARD_JS)
        except PlaywrightError:
            continue


async def remove_dom_submit_guard(page: Page) -> None:
    """Deactivate and remove DOM capture-phase Submit guard listeners on page and frames."""
    targets = [page, *[f for f in readable_frames(page) if f != page.main_frame]]
    for target in targets:
        try:
            await target.evaluate(_REMOVE_DOM_SUBMIT_GUARD_JS)
        except PlaywrightError:
            continue


async def check_dom_guard_triggered(page: Page) -> None:
    """Raise SubmitGuardrailTriggered if the DOM-layer guard blocked a Submit attempt."""
    targets = [page, *[f for f in readable_frames(page) if f != page.main_frame]]
    for target in targets:
        eval_fn = getattr(target, "evaluate", None)
        if not callable(eval_fn):
            continue
        try:
            blocked = await eval_fn("() => window.__wpSubmitGuardBlocked || null")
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


class _LoopWatch(logging.Handler):
    """Watches browser-use's "step N: <code>" log lines; trips after the same
    code three times in a row (e.g. the 35B repeating "import ast")."""

    def __init__(self, task: asyncio.Task[Any], repeats: int = 3) -> None:
        super().__init__(level=logging.INFO)
        self.task, self.repeats = task, repeats
        self.last: str | None = None
        self.count = 0
        self.tripped = False

    def emit(self, record: logging.LogRecord) -> None:
        msg = record.getMessage()
        m = re.match(r"step \d+: (.*)", msg, re.S)
        if not m:
            return
        code = m.group(1).strip()
        self.count = self.count + 1 if code == self.last else 1
        self.last = code
        if self.count >= self.repeats and not self.tripped:
            self.tripped = True
            self.task.cancel()


async def _start_on_job_tab(browser: Any, pw_browser: Any, page_url: str | None) -> bool:
    """browser-use attaches a new blank tab of its own when several tabs are
    open, so the agent saw about:blank (or picked the wrong tab) and every run
    left one more blank tab. Start it now and attach it to the job's tab."""
    try:
        pages = [pg for ctx in pw_browser.contexts for pg in ctx.pages]
    except Exception:  # noqa: BLE001
        return False
    page = pick_work_page_sync(pages, page_url)
    if page is None or not hasattr(browser, "_attach_agent_tab"):
        return False
    target_id = await page_target_id(page)
    if not target_id:
        return False
    try:
        await browser.start()
        browser._agent_tab = target_id
        await asyncio.to_thread(browser._attach_agent_tab)
    except Exception as exc:  # noqa: BLE001 - the agent can still switch tabs itself
        logger.debug("Could not attach the agent to the job tab: %r", exc)
        return False
    return True


async def _close_blank_tabs(pw_browser: Any) -> int:
    """Close about:blank tabs the agent left behind (never the last tab)."""
    closed = 0
    try:
        contexts = list(pw_browser.contexts)
    except Exception:  # noqa: BLE001
        return 0
    for ctx in contexts:
        try:
            pages = [pg for pg in ctx.pages if not pg.is_closed()]
            blanks = [pg for pg in pages if getattr(pg, "url", None) in ("", "about:blank")]
        except Exception:  # noqa: BLE001 - a context closing under us
            continue
        if len(blanks) == len(pages):
            blanks = blanks[1:]  # keep one so the window stays open
        for pg in blanks:
            try:
                await pg.close()
                closed += 1
            except Exception:  # noqa: BLE001
                continue
    return closed


async def _run_guarded(agent: Any, max_steps: int, timeout_s: float) -> Any:
    """agent.run with a time limit and loop detection. Returns the history, or a
    failed Tier2Result when stopped."""
    task = asyncio.ensure_future(agent.run(max_steps=max_steps))
    watch = _LoopWatch(task)
    loop_logger = logging.getLogger("browser_use.agent.loop")
    loop_logger.addHandler(watch)
    try:
        return await asyncio.wait_for(task, timeout=timeout_s)
    except asyncio.CancelledError:
        if not watch.tripped:
            raise
        logger.warning("Browser agent stopped: repeated %r %s times", (watch.last or "")[:80], watch.count)
        return Tier2Result(completed=False, summary=f"Stopped: agent repeated the same step ({(watch.last or '')[:60]})")
    except asyncio.TimeoutError:
        logger.warning("Browser agent stopped after %ss", timeout_s)
        return Tier2Result(completed=False, summary=f"Stopped after {int(timeout_s)}s")
    finally:
        loop_logger.removeHandler(watch)


class Tier2BrowserUseRunner:
    """browser-use==1.0.9 local Ollama fallback runner with Submit guardrails."""

    def __init__(self, settings: Settings) -> None:
        Settings.validate_loopback_ollama_url(settings.ollama_base_url)
        self.settings = settings
        self.gemini_api_key: str | None = None  # set by the orchestrator for Tier 4

    async def model_has_vision(self, model: str) -> bool:
        """Ollama /api/show lists "vision" in capabilities for image models."""
        try:
            async with httpx.AsyncClient(timeout=10.0, trust_env=False) as client:
                r = await client.post(
                    f"{self.settings.ollama_base_url}/api/show", json={"model": model}
                )
                return "vision" in (r.json().get("capabilities") or [])
        except (httpx.HTTPError, ValueError):
            return False

    async def long_context_model(self, model: str) -> str:
        """Ollama's OpenAI endpoint can't set num_ctx per request, so make (once) a
        tagged copy of the model with a bigger context window. No weights copied."""
        ctx = self.settings.agent_num_ctx
        name = f"{model.replace(':', '-')}-wp{ctx // 1024}k"
        try:
            async with httpx.AsyncClient(timeout=120.0, trust_env=False) as client:
                show = await client.post(f"{self.settings.ollama_base_url}/api/show", json={"model": name})
                if show.status_code == 200:
                    return name
                made = await client.post(
                    f"{self.settings.ollama_base_url}/api/create",
                    json={"model": name, "from": model, "parameters": {"num_ctx": ctx}, "stream": False},
                )
                if made.status_code == 200:
                    return name
                logger.warning("Could not create %s: %s %s", name, made.status_code, made.text[:200])
        except httpx.HTTPError as exc:
            logger.warning("Could not create %s: %r", name, exc)
        return model

    async def unload_model(self, model: str) -> None:
        """Free VRAM before the next model loads (keep_alive=0 unloads)."""
        try:
            async with httpx.AsyncClient(timeout=30.0, trust_env=False) as client:
                await client.post(
                    f"{self.settings.ollama_base_url}/api/generate",
                    json={"model": model, "keep_alive": 0},
                )
        except httpx.HTTPError:
            pass

    def build_guarded_controller(self) -> GuardedController:
        """Create a guarded browser-use Controller blocking Submit controls."""
        return GuardedController()

    def build_task_prompt(
        self,
        remaining_fields: list[dict[str, Any]],
        profile_context: dict[str, Any],
        learned_answers: dict[str, str],
        drafted_answers: list[dict[str, Any]],
        page_url: str | None = None,
    ) -> str:
        """Build a secret-free prompt for Tier 2 screening/unknown field completion."""
        safe_fields = sanitize_for_llm(remaining_fields)
        safe_profile = sanitize_for_llm(profile_context)
        safe_learned = sanitize_for_llm(learned_answers)
        safe_drafted = sanitize_for_llm(drafted_answers)

        tab_hint = (
            f"The application form is already open in the tab at {page_url}. If your current tab is "
            "about:blank or another page, switch to that tab first; never open a new tab or navigate away.\n"
            if page_url
            else ""
        )
        return (
            "Complete ONLY the remaining required job application form fields on the currently open browser tab.\n"
            "You must ACT on the page (run js(...) / click). A written list or table of answers does nothing "
            "and counts as failure.\n"
            f"{tab_hint}"
            "Strict safety rules:\n"
            "1. Never click any final submission button (Submit, Submit Application, Apply Now, Send Application, Confirm Submission, Complete Application, or the final Review Next button).\n"
            "2. Stop once all remaining fields are filled or when the Review step is reached.\n"
            "3. Never attempt to solve or bypass CAPTCHA, OTP, MFA, or login gates.\n"
            "4. Use only the sanitized candidate context, learned answers, and drafted answers below.\n"
            "5. Call the python tool (not finish_from_repl) to run js(...) that sets each remaining field's DOM .value "
            "(matching by id/name/label) and dispatches input and change events, verify the DOM value with js(...), and only then call finish. "
            "For text inputs/textareas use the native value setter so React/Vue forms keep the value "
            "(Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value').set.call(el, v)); "
            "for checkboxes/radios set .checked (or click the element) instead of .value; "
            "for <select> pick the option whose text or value matches and set select.value to that option's value. "
            "Fields with field_type \"dropdown\" are custom lists (not <select>): setting .value does NOT work. "
            "Click the field to open it, type a few letters if it filters, then click the matching option and check it shows. "
            "Fields with field_type \"radio\" list their options: click the option that matches. "
            "suggested_answer, when present, is the answer to pick.\n\n"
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
        page_url: str | None = None,
        tier: int = 2,
    ) -> Tier2Result:
        """Attach to existing Chromium via CDP and fill remaining fields.

        tier 2 = qwen3:8b (fast, text only); tier 3 = the 35B model with vision.
        """
        Settings.validate_loopback_ollama_url(self.settings.ollama_base_url)
        task_prompt = self.build_task_prompt(
            remaining_fields=remaining_fields,
            profile_context=profile_context,
            learned_answers=learned_answers,
            drafted_answers=drafted_answers,
            page_url=page_url,
        )
        result = await self._run_agent(
            cdp_url, task_prompt, max_steps=15 if tier < 3 else 25, tier=tier,
            page_url=page_url,
        )
        if result.completed and result.actions_taken <= 1:
            # Answered in text without touching the page: try once more, firmly.
            logger.info("Tier %s agent finished without acting; retrying once", tier)
            result = await self._run_agent(
                cdp_url,
                task_prompt + "\nYour previous attempt only wrote text and changed nothing. "
                "Text answers are ignored: run js(...) / click on the page now.",
                max_steps=15 if tier < 3 else 25,
                tier=tier,
                page_url=page_url,
            )
            if result.actions_taken <= 1:
                result.completed = False
                result.summary = "Agent finished without acting on the page"
        return result

    def build_navigation_prompt(self, page_url: str | None = None) -> str:
        """Prompt for getting from a job posting to the first page of its form."""
        where = (
            f"The job posting is open in the tab at {page_url}. If your current tab is about:blank, "
            "switch to that tab first.\n"
            if page_url
            else ""
        )
        return (
            "Get from this job posting to the job APPLICATION FORM, then stop.\n"
            f"{where}"
            "Steps:\n"
            "1. Close any cookie banner (Accept).\n"
            "2. Click the button or link that starts the application: Apply, Apply now, Apply for this job, "
            "Start application, Apply with resume, I'm interested. It may open a new tab: if so, switch to it.\n"
            "3. If a sign-in page shows, STOP and call done (a human or the app signs in). Never create an account.\n"
            "4. Call done as soon as the page shows application form fields (name, email, resume upload, questions). "
            "Do NOT fill anything.\n"
            "Strict safety rules: never click Submit, Submit application, Send application, Confirm submission, "
            "Complete application or Finish; never solve CAPTCHA/OTP; never navigate to a different job.\n"
        )

    async def navigate_to_form(
        self, cdp_url: str, page_url: str | None = None, max_steps: int = 8, tier: int = 2
    ) -> Tier2Result:
        """Let the agent click through Apply buttons Tier 1 didn't recognise.

        Same guardrails as filling: the DOM guard blocks every Submit, and only
        lets "Apply now" through on a page with no form fields.
        """
        Settings.validate_loopback_ollama_url(self.settings.ollama_base_url)
        return await self._run_agent(
            cdp_url,
            self.build_navigation_prompt(page_url),
            max_steps=max_steps if tier < 3 else max_steps + 6,
            allow_entry_apply=True,
            tier=tier,
            page_url=page_url,
        )

    async def _run_agent(
        self,
        cdp_url: str,
        task_prompt: str,
        max_steps: int,
        allow_entry_apply: bool = False,
        tier: int = 2,
        page_url: str | None = None,
    ) -> Tier2Result:
        big = tier >= 3
        cloud = tier >= 4 and bool(getattr(self, "gemini_api_key", None))
        if cloud:
            # Tier 4: Gemini (cloud, vision). Only when a key is saved.
            llm = ChatGoogle(model=self.settings.gemini_model, api_key=self.gemini_api_key)
        else:
            model = (
                await self.long_context_model(self.settings.ollama_reasoning_model)
                if big
                else self.settings.ollama_agent_model
            )
            llm = ChatOpenAI(
                model=model,
                base_url=f"{self.settings.ollama_base_url}/v1",
                api_key="ollama",
                temperature=0.0,
                # Tier 3 thinks a little (low = still quick); Tier 2 doesn't.
                reasoning_effort="low" if big else "none",
            )
        browser = Browser(cdp_url=cdp_url, keep_alive=True)
        controller = (
            GuardedController(allow_entry_apply=True)
            if allow_entry_apply
            else self.build_guarded_controller()
        )
        agent = Agent(
            task=task_prompt,
            llm=llm,
            browser=browser,
            controller=controller,
            # browser-use 1.0: screenshots are on unless use_vision=False.
            **({} if cloud or (big and await self.model_has_vision(self.settings.ollama_reasoning_model))
               else {"use_vision": False}),
            max_context_chars=self.settings.agent_max_context_chars if big and not cloud else None,
            judge=False,
        )

        async with AsyncExitStack() as stack:
            pw_browser = None
            page_guard_tasks: set[asyncio.Task[Any]] = set()
            ctx_handlers: list[tuple[Any, Any]] = []
            page_handlers: list[tuple[Page, Any]] = []

            if await _is_cdp_reachable(cdp_url):
                try:
                    pw = await stack.enter_async_context(async_playwright())
                    connected_browser = await pw.chromium.connect_over_cdp(cdp_url)

                    async def _cleanup_pw(target_browser: Any = connected_browser) -> None:
                        for ctx, handler in ctx_handlers:
                            try:
                                ctx.remove_listener("page", handler)
                            except Exception:  # noqa: BLE001
                                pass
                        for pg, handler in page_handlers:
                            try:
                                pg.remove_listener("domcontentloaded", handler)
                            except Exception:  # noqa: BLE001
                                pass
                        if page_guard_tasks:
                            await asyncio.gather(*page_guard_tasks, return_exceptions=True)
                        if target_browser is not None:
                            for ctx in target_browser.contexts:
                                for pg in ctx.pages:
                                    if not pg.is_closed():
                                        try:
                                            await remove_dom_submit_guard(pg)
                                        except (PlaywrightError, OSError):
                                            pass
                            await _close_blank_tabs(target_browser)
                            try:
                                await target_browser.close()
                            except (PlaywrightError, OSError):
                                pass

                    stack.push_async_callback(_cleanup_pw)

                    async def _cleanup_browser_use() -> None:
                        if getattr(browser, "_cdp_client_root", None) is None:
                            return
                        for attr in ("stop", "close"):
                            fn = getattr(browser, attr, None)
                            if callable(fn):
                                try:
                                    res = fn()
                                    if asyncio.iscoroutine(res):
                                        await asyncio.wait_for(res, timeout=2.0)
                                except Exception:  # noqa: BLE001
                                    pass
                                break

                    stack.push_async_callback(_cleanup_browser_use)

                    def _schedule_page_guard(new_page: Page) -> None:
                        async def _guard_new() -> None:
                            try:
                                await install_dom_submit_guard(
                                    new_page, add_init=False, allow_entry_apply=allow_entry_apply
                                )
                            except (PlaywrightError, OSError):
                                pass

                        def _on_dom_loaded(_pg: Page) -> None:
                            t = asyncio.create_task(_guard_new())
                            page_guard_tasks.add(t)
                            t.add_done_callback(page_guard_tasks.discard)

                        new_page.on("domcontentloaded", _on_dom_loaded)
                        page_handlers.append((new_page, _on_dom_loaded))

                        task = asyncio.create_task(_guard_new())
                        page_guard_tasks.add(task)
                        task.add_done_callback(page_guard_tasks.discard)

                    guarded_contexts = 0
                    for ctx in connected_browser.contexts:
                        try:
                            await ctx.add_init_script(
                                f"window.__wpAllowEntryApply = {json.dumps(bool(allow_entry_apply))};"
                            )
                            await ctx.add_init_script(f"({_DOM_SUBMIT_GUARD_JS})();")
                            ctx.on("page", _schedule_page_guard)
                            ctx_handlers.append((ctx, _schedule_page_guard))
                            for pg in ctx.pages:
                                if not pg.is_closed():
                                    try:
                                        await install_dom_submit_guard(
                                            pg, add_init=False, allow_entry_apply=allow_entry_apply
                                        )
                                    except (PlaywrightError, OSError):
                                        continue
                            guarded_contexts += 1
                        except (PlaywrightError, OSError) as ctx_exc:
                            logger.warning("Skipping closed/unreachable browser context during DOM guard attach: %s", ctx_exc)
                    if connected_browser.contexts and guarded_contexts == 0:
                        raise PlaywrightError("No browser contexts accepted DOM submit guard")
                    pw_browser = connected_browser
                except (PlaywrightError, OSError, TimeoutError) as exc:
                    raise RuntimeError(
                        f"Refusing to run autonomous browser agent without DOM submit guard: {exc}"
                    ) from exc

            if pw_browser is not None:
                await _start_on_job_tab(browser, pw_browser, page_url)

            history = await _run_guarded(agent, max_steps, timeout_s=420 if big else 240)
            if isinstance(history, Tier2Result):
                return history  # stopped: looping or out of time

            if pw_browser is not None:
                if page_guard_tasks:
                    await asyncio.gather(*page_guard_tasks, return_exceptions=True)
                for ctx in pw_browser.contexts:
                    for pg in ctx.pages:
                        if not pg.is_closed():
                            await check_dom_guard_triggered(pg)

        status = getattr(history, "status", None)
        error = getattr(history, "error", None)
        if status == "error" or error:
            raise RuntimeError(f"Tier 2 agent failed: {error or status}")

        steps = getattr(history, "steps", 0) or 0
        final_fn = getattr(history, "final_result", None)
        summary = final_fn() if callable(final_fn) else getattr(history, "text", "")
        completed = (status == "completed") if status is not None else True
        final_url = None
        urls_fn = getattr(history, "urls", None)
        if callable(urls_fn):
            try:
                visited = [u for u in (urls_fn() or []) if u]
                final_url = visited[-1] if visited else None
            except Exception:  # noqa: BLE001
                final_url = None
        logger.info(
            "browser-use finished: steps=%s final_url=%s summary=%r",
            steps, final_url, str(summary or "")[:300],
        )
        return Tier2Result(
            completed=completed,
            guardrail_triggered=False,
            actions_taken=int(steps),
            summary=str(summary or ""),
            final_url=final_url,
        )
