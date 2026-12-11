"""JavaScript snippets that read a page: its form fields, Apply/Next buttons, cookie bars and sign-in choosers."""

from __future__ import annotations

import logging

logger = logging.getLogger(__name__)


_INSPECT_CONTROLS_JS = """
() => {
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    if (el.offsetParent === null && style.position !== 'fixed') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };

  const getLabelText = (el) => {
    if (el.id) {
      const explicit = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (explicit && explicit.textContent) return explicit.textContent.trim();
    }
    const parentLabel = el.closest('label');
    if (parentLabel) {
      const clone = parentLabel.cloneNode(true);
      clone.querySelectorAll('input, select, textarea').forEach((n) => n.remove());
      const txt = (clone.textContent || '').trim();
      if (txt) return txt;
    }
    const ariaLabel = el.getAttribute('aria-label');
    if (ariaLabel) return ariaLabel.trim();
    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      const parts = labelledBy.split(/\\s+/)
        .map((id) => document.getElementById(id)?.textContent?.trim() || '')
        .filter(Boolean);
      if (parts.length) return parts.join(' ');
    }
    if (el.getAttribute('placeholder')) return el.getAttribute('placeholder').trim();
    return (el.getAttribute('data-automation-id') || el.name || el.id || '').trim();
  };

  // Custom dropdowns keep the chosen option in a div, not in the input.
  const shownChoice = (el) => {
    const ctl = el.closest('[class*="__control"], [class*="-control"], .v-field, .v-select, .select2-container');
    if (!ctl) return '';
    const sv = ctl.querySelector('[class*="single-value"], [class*="singleValue"], .v-select__selection, .select2-selection__rendered');
    let shown = ((sv ? sv.textContent : ctl.innerText) || '').replace(/\\s+/g, ' ').trim();
    if (!shown || /^(select|choose|please select)\\b[\\s.…]*$/i.test(shown) || shown === (el.getAttribute('placeholder') || '').trim()) return '';
    return shown;
  };
  // Nearest section heading above a field ("Education", "Employment").
  const sectionOf = (el) => {
    for (let n = el, i = 0; n && n !== document.body && i < 12; n = n.parentElement, i++) {
      for (let s = n.previousElementSibling, j = 0; s && j < 20; s = s.previousElementSibling, j++) {
        if (/^(H[1-4]|LEGEND)$/.test(s.tagName)) return s.textContent.replace(/\\s+/g, ' ').trim().slice(0, 60);
        const h = s.querySelector && s.querySelector('h1, h2, h3, h4, legend');
        if (h && s.querySelectorAll('input, select, textarea').length === 0) return h.textContent.replace(/\\s+/g, ' ').trim().slice(0, 60);
      }
    }
    return '';
  };
  // Job-alert / saved-search / site-search widgets that sit on a job posting
  // (SuccessFactors "Create Alert", Radancy search bar) are not the application.
  const sideWidgetRe = /(save-?search|job-?alerts?|jobalert|search-?form|searchwell|keywordsearch|newsletter|subscribe-frequency)/i;
  const inSideWidget = (el) => {
    const lab = ((el.labels && el.labels[0] && el.labels[0].textContent) || el.getAttribute('aria-label') || '').toLowerCase();
    if (/(receive (an |job )?alerts?|how often|alert frequency|job alerts?\\b)/.test(lab)) return true;
    const form = el.closest('form');
    if (form) {
      const act = (form.getAttribute('action') || '').split('?')[0].split('/').filter(Boolean).pop() || '';
      if (form.getAttribute('role') === 'search' || act === 'search') return true;
    }
    for (let n = el.parentElement, i = 0; n && n !== document.body && i < 10; n = n.parentElement, i++) {
      const hint = (n.id || '') + ' ' + (typeof n.className === 'string' ? n.className : '');
      if (sideWidgetRe.test(hint)) return true;
    }
    return false;
  };
  const results = [];
  // Workday "Select One" dropdowns are <button aria-haspopup="listbox">, not inputs.
  const controls = document.querySelectorAll('input, select, textarea, button[aria-haspopup="listbox"]');
  let idx = 0;
  for (const el of controls) {
    if (el.disabled) continue;
    const tag = el.tagName.toLowerCase();
    let inputType = tag === 'input'
      ? (el.getAttribute('type') || 'text').toLowerCase()
      : (tag === 'button' ? 'dropdown' : tag);
    // readonly means nothing for radios/checkboxes (Eightfold marks them readonly).
    if (el.readOnly && !['radio', 'checkbox'].includes(inputType)) continue;
    // Custom dropdowns (Vuetify, react-select...): a text box that opens a list.
    // Typing into them doesn't pick an option, so Tier 2 clicks them instead.
    if (tag === 'input' && ['text', 'search', ''].includes(inputType) && (
      el.getAttribute('role') === 'combobox' ||
      el.getAttribute('aria-haspopup') === 'listbox' ||
      el.getAttribute('aria-autocomplete') === 'list'
    )) inputType = 'dropdown';
    // ATS upload widgets hide the real <input type="file"> behind a styled button.
    if (inputType !== 'file' && !isVisible(el)) continue;
    if (['hidden', 'submit', 'button', 'reset', 'image'].includes(inputType)) {
      continue;
    }
    if (inSideWidget(el)) continue;

    const token = `wp-f-${idx++}`;
    el.setAttribute('data-wp-field-id', token);

    let rawLabel = getLabelText(el);
    // Upload widgets label the hidden file box with its button text ("Attach");
    // the real question sits on the group (Greenhouse "Please upload a copy of
    // your unofficial transcript *", which got the resume before).
    const group = el.closest('[role="group"][aria-labelledby], fieldset');
    const genericUpload = /^(attach|upload|browse|choose( a)? file|select( a)? file)?$/i;
    if (inputType === 'file' && group && genericUpload.test(rawLabel.trim())) {
      const gl = group.tagName === 'FIELDSET'
        ? group.querySelector('legend')
        : document.getElementById(group.getAttribute('aria-labelledby').split(/\\s+/)[0]);
      const gt = gl ? gl.textContent.replace(/\\s+/g, ' ').trim() : '';
      if (gt) rawLabel = gt;
    }
    const cleanLabel = rawLabel.replace(/\\s*\\*\\s*$/, '').trim();
    const required = Boolean(
      el.required ||
      el.getAttribute('aria-required') === 'true' ||
      rawLabel.includes('*') ||
      (inputType === 'file' && group && group.getAttribute('aria-required') === 'true')
    );

    const item = {
      token,
      tag,
      field_type: inputType,
      label: cleanLabel,
      name: el.getAttribute('name') || '',
      id: el.getAttribute('id') || '',
      automation_id: el.getAttribute('data-automation-id') || '',
      placeholder: el.getAttribute('placeholder') || '',
      required,
      value: '',
      selected_text: '',
      checked: false,
      has_file: false,
      options: [],
    };

    if (tag === 'select') {
      item.value = el.value || '';
      const selOpt = el.selectedOptions && el.selectedOptions[0];
      item.selected_text = selOpt ? (selOpt.textContent || '').trim() : '';
      item.options = Array.from(el.options).map((o) => ({
        value: o.value,
        text: (o.textContent || '').trim(),
      }));
    } else if (inputType === 'file') {
      item.has_file = Boolean(el.files && el.files.length > 0);
    } else if (inputType === 'checkbox' || inputType === 'radio') {
      item.checked = Boolean(el.checked);
      item.value = el.value || '';
      if (inputType === 'radio') {
        // The question a Yes/No radio answers: legend / radiogroup label, or the
        // first line of the smallest container holding the whole group.
        const sameGroup = (n) => el.name
          ? n.querySelectorAll(`input[type="radio"][name="${CSS.escape(el.name)}"]`).length
          : n.querySelectorAll('input[type="radio"]').length;
        let question = '';
        // Eightfold: aria-label="Yes, Are you willing to relocate?" (most specific).
        const al0 = el.getAttribute('aria-label') || '';
        if (item.label && al0.startsWith(item.label + ', ')) question = al0.slice(item.label.length + 2);
        // A legend only names this question when its fieldset holds just this
        // group (Eightfold wraps a whole section in one fieldset).
        const fs = !question && el.closest('fieldset');
        const legend = fs && fs.querySelector('legend');
        if (legend && el.name) {
          const names = new Set(Array.from(fs.querySelectorAll('input[type="radio"]')).map((r) => r.name));
          if (names.size === 1) question = legend.textContent.trim();
        }
        const rg = !question && el.closest('[role="radiogroup"]');
        if (rg) {
          const by = rg.getAttribute('aria-labelledby');
          question = (rg.getAttribute('aria-label') ||
            (by ? by.split(/\\s+/).map((id) => document.getElementById(id)?.textContent?.trim() || '').join(' ') : '')).trim();
        }
        if (!question) {
          for (let n = el.parentElement, i = 0; n && n !== document.body && i < 8; n = n.parentElement, i++) {
            if (sameGroup(n) >= 2) {
              // First line of the container once the options ("Yes", "No") are gone.
              const clone = n.cloneNode(true);
              clone.querySelectorAll('input[type="radio"]').forEach((r) => {
                const lab = (r.id && clone.querySelector(`label[for="${CSS.escape(r.id)}"]`)) || r.closest('label');
                (lab || r).remove();
              });
              const line = (clone.textContent || '').split("\\n").map((t) => t.replace(/\\s+/g, ' ').trim())
                .find((t) => t);
              if (line) { question = line; break; }
            }
          }
        }
        if (!question) {
          // Eightfold: aria-label="Yes, Are you willing to relocate?"
          const al = el.getAttribute('aria-label') || '';
          const opt = item.label || '';
          if (opt && al.startsWith(opt + ', ')) question = al.slice(opt.length + 2);
        }
        const rgReq = el.closest('[role="radiogroup"]');
        if (/\\*\\s*$/.test(question) || (rgReq && rgReq.getAttribute('aria-required') === 'true')) {
          item.required = true;
        }
        if (question && question !== item.label) item.question = question.replace(/\\s*\\*\\s*$/, '').trim();
        const groupRoot = el.name ? document : (el.closest('fieldset, [role="radiogroup"]') || el.parentElement);
        item.group_checked = Array.from(groupRoot.querySelectorAll(
          el.name ? `input[type="radio"][name="${CSS.escape(el.name)}"]` : 'input[type="radio"]'
        )).some((r) => r.checked);
      }
    } else if (tag === 'button') {
      // The button shows the choice ("Canada") or a prompt ("Select One").
      const shown = (el.innerText || el.textContent || '').replace(/\\s+/g, ' ').trim();
      item.value = /^(select one|select|choose one|choose|please select|no selection)$/i.test(shown) ? '' : shown;
      // Workday's aria-label is "Country Canada Required": the real label is the <label for>.
      if (/\\brequired\\b/i.test(el.getAttribute('aria-label') || '')) item.required = true;
      if (item.label === (el.getAttribute('aria-label') || '').trim()) {
        item.label = item.label.replace(/\\s+required$/i, '').replace(shown, '').replace(/\\s+/g, ' ').trim();
      }
    } else {
      item.value = el.value || '';
      if (inputType === 'dropdown' && !item.value.trim()) item.value = shownChoice(el);
      // Workday multi-select prompts show picks as chips next to an empty search box.
      const ms = el.closest('[data-automation-id="multiSelectContainer"]');
      if (ms && !item.value.trim()) {
        const chips = Array.from(ms.querySelectorAll('[data-automation-id="selectedItem"]'))
          .map((c) => (c.textContent || '').replace(/\\s+/g, ' ').trim()).filter(Boolean);
        if (chips.length) item.value = chips.join(', ');
      }
      if (ms || el.getAttribute('data-automation-id') === 'searchBox') item.field_type = 'dropdown';
      // SuccessFactors keeps its "No Selection" placeholder as the value.
      if (item.field_type === 'dropdown' && /^(no selection|select one|please select)$/i.test(item.value.trim())) item.value = '';
    }
    item.section = sectionOf(el);

    results.push(item);
  }
  return results;
}
"""


# Snapshot of a generic (non-Workday) page: how many real application fields it
# has, whether it looks like a review step, and the clickable controls that
# could open the form (Apply...) or move the wizard forward (Next/Continue).
_PAGE_STATE_JS = """
() => {
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    if (el.offsetParent === null && style.position !== 'fixed') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const norm = (v) => (v || '').replace(/\\s+/g, ' ').trim();
  // Visible words only: drop icon glyphs / icon-font ligatures ("list_alt").
  const cleanLabel = (el) => {
    const clone = el.cloneNode(true);
    clone.querySelectorAll('svg, i, img, [aria-hidden="true"], .material-icons, .material-icons-outlined, .material-symbols-outlined, [class*="icon" i]')
      .forEach((n) => n.remove());
    return norm(clone.textContent || '') ||
      norm(el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title') || '');
  };
  const chrome = 'header, nav, footer, [role="search"], [role="navigation"], [role="banner"], [role="contentinfo"]';
  const cookieRe = /(cookie|consent|onetrust|gdpr|truste|privacy-banner)/i;
  const inCookieBanner = (el, includeSelf) => {
    for (let n = includeSelf ? el : el.parentElement; n && n !== document.body; n = n.parentElement) {
      const hint = [n.id || '', typeof n.className === 'string' ? n.className : '', n.getAttribute('aria-label') || ''].join(' ');
      if (cookieRe.test(hint)) return true;
    }
    return false;
  };

  // Job-alert / saved-search / site-search widgets that sit on a job posting
  // (SuccessFactors "Create Alert", Radancy search bar) are not the application.
  const sideWidgetRe = /(save-?search|job-?alerts?|jobalert|search-?form|searchwell|keywordsearch|newsletter|subscribe-frequency)/i;
  const inSideWidget = (el) => {
    const lab = ((el.labels && el.labels[0] && el.labels[0].textContent) || el.getAttribute('aria-label') || '').toLowerCase();
    if (/(receive (an |job )?alerts?|how often|alert frequency|job alerts?\\b)/.test(lab)) return true;
    const form = el.closest('form');
    if (form) {
      const act = (form.getAttribute('action') || '').split('?')[0].split('/').filter(Boolean).pop() || '';
      if (form.getAttribute('role') === 'search' || act === 'search') return true;
    }
    for (let n = el.parentElement, i = 0; n && n !== document.body && i < 10; n = n.parentElement, i++) {
      const hint = (n.id || '') + ' ' + (typeof n.className === 'string' ? n.className : '');
      if (sideWidgetRe.test(hint)) return true;
    }
    return false;
  };
  document.querySelectorAll('[data-wp-cand]').forEach((n) => n.removeAttribute('data-wp-cand'));

  let fieldCount = 0;
  let hasFile = false;
  let hasTextarea = false;
  for (const el of document.querySelectorAll('input, select, textarea')) {
    if (el.disabled) continue;
    const tag = el.tagName.toLowerCase();
    const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : tag;
    if (['hidden', 'submit', 'button', 'reset', 'image', 'search', 'password'].includes(type)) continue;
    if (type === 'file') {
      if (el.closest('form') || isVisible(el)) { hasFile = true; fieldCount += 1; }
      continue;
    }
    if (!isVisible(el)) continue;
    if (el.closest(chrome) || inCookieBanner(el, false)) continue;
    const hint = [el.name, el.id, el.placeholder, el.getAttribute('aria-label') || ''].join(' ').toLowerCase();
    if (/(search|keyword|query|filter|newsletter|subscribe)/.test(hint)) continue;
    if (inSideWidget(el)) continue;
    if (tag === 'textarea') hasTextarea = true;
    fieldCount += 1;
  }

  const headingText = Array.from(document.querySelectorAll(
    'h1, h2, h3, legend, [role="heading"], [aria-current="step"], [data-automation-id="stepTitle"]'
  )).filter(isVisible).map((n) => norm(n.textContent)).join(' | ').toLowerCase();
  const review = /(review (your|my|and|&) ?(application|submit)?|^review$|\\| review|review \\||application summary|confirm (your )?submission|review & submit|review and submit)/.test(headingText);

  // Something else (a popup's glass, an overlay) is on top of the control.
  const isCovered = (el) => {
    const r = el.getBoundingClientRect();
    const x = r.left + r.width / 2;
    const y = r.top + r.height / 2;
    if (x < 0 || y < 0 || x >= window.innerWidth || y >= window.innerHeight) return false;
    const hit = document.elementFromPoint(x, y);
    return Boolean(hit) && hit !== el && !el.contains(hit) && !hit.contains(el);
  };
  const controls = [];
  let idx = 0;
  for (const el of document.querySelectorAll('button, a, [role="button"], input[type="button"], input[type="submit"]')) {
    if (!isVisible(el)) continue;
    const label = cleanLabel(el);
    if (!label || label.length > 60) continue;
    const low = label.toLowerCase();
    const href = (el.getAttribute('href') || '').toLowerCase();
    if (href.startsWith('mailto:') || href.startsWith('tel:') || href.startsWith('javascript:alert')) continue;
    let kind = null;
    if (/(apply|application|interested)/.test(low)) kind = 'entry';
    else if (/^(next|continue|proceed|save (and|&) (continue|next)|next step|continue to next step)\\b/.test(low)) kind = 'forward';
    else if (/^(accept|allow|i accept|agree)/.test(low) && inCookieBanner(el, true)) kind = 'cookie';
    if (!kind) continue;
    const token = String(idx++);
    el.setAttribute('data-wp-cand', token);
    controls.push({
      token,
      kind,
      label,
      control_type: (el.getAttribute('type') || el.tagName || '').toLowerCase(),
      automation_id: el.getAttribute('data-automation-id') || null,
      external_oauth: /(linkedin|indeed|glassdoor|facebook|google)\\./.test(href)
        || /(linkedin|indeed|glassdoor|facebook|google|seek|xing)/.test(low),
      // "Apply now ▾": opens a menu (Apply Now / Apply with LinkedIn) instead of the form.
      menu_toggle: ['true', 'menu'].includes((el.getAttribute('aria-haspopup') || '').toLowerCase())
        || /dropdown/i.test(el.getAttribute('data-toggle') || el.getAttribute('data-bs-toggle') || ''),
      in_menu: Boolean(el.closest('[role="menu"], .dropdown-menu')) || el.getAttribute('role') === 'menuitem',
      // Workday "Start Your Application" popup: the posting's Apply button stays
      // visible under the popup's glass, so it must not be clicked again.
      in_dialog: Boolean(el.closest('[role="dialog"], [aria-modal="true"], [data-automation-activepopup="true"]')),
      covered: isCovered(el),
    });
  }
  return { fieldCount, hasFile, hasTextarea, review, headingText: headingText.slice(0, 300), controls };
}
"""

# Cheap fingerprint used to notice an SPA re-render after a click.
_PAGE_SIGNATURE_JS = """
() => {
  const parts = [location.href];
  document.querySelectorAll('h1, h2, h3, legend').forEach((n) => parts.push((n.textContent || '').trim().slice(0, 60)));
  document.querySelectorAll('input, select, textarea').forEach((n) => parts.push(n.name || n.id || n.type || ''));
  return parts.join('|').slice(0, 4000);
}
"""

# "Apply as guest" / "Continue without an account": no login needed at all.
_FIND_GUEST_OPTION_JS = """
() => {
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  document.querySelectorAll('[data-wp-guest]').forEach((n) => n.removeAttribute('data-wp-guest'));
  const re = /^(apply|continue|proceed)( as (a )?guest| without (an |creating an |signing in|logging in|account)( account)?)$|^guest (apply|application|checkout)$/;
  for (const el of document.querySelectorAll('a, button, [role="button"], input[type="button"]')) {
    if (!isVisible(el)) continue;
    const label = (el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim().toLowerCase();
    if (label.length <= 50 && re.test(label)) {
      el.setAttribute('data-wp-guest', '1');
      return label;
    }
  }
  return null;
}
"""

_FIND_EMAIL_SIGNIN_OPTION_JS = """
() => {
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  document.querySelectorAll('[data-wp-email-signin]').forEach((n) => n.removeAttribute('data-wp-email-signin'));
  const re = /^((sign|log) ?in|login|continue|sign up|create (an )?account) (with|using|via) (your )?(email|e-mail)( address)?$|^(use|continue with) (your )?(email|e-mail)( address)?$/;
  for (const el of document.querySelectorAll('a, button, [role="button"], input[type="button"]')) {
    if (!isVisible(el)) continue;
    const label = (el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim().toLowerCase();
    if (label.length <= 50 && re.test(label)) {
      el.setAttribute('data-wp-email-signin', '1');
      return label;
    }
  }
  return null;
}
"""

# Cookie banners: prefer Decline / Reject (fewest cookies), else Accept. A
# button counts when a nearby container talks about cookies.
_DISMISS_COOKIE_JS = """
() => {
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const inBanner = (el) => {
    for (let n = el.parentElement, i = 0; n && n !== document.body && i < 6; n = n.parentElement, i++) {
      const hint = [n.id || '', typeof n.className === 'string' ? n.className : '', n.getAttribute('aria-label') || ''].join(' ');
      if (/(cookie|consent|onetrust|gdpr|truste)/i.test(hint)) return true;
      const text = (n.innerText || '');
      if (text.length < 1500 && /cookie/i.test(text)) return true;
    }
    return false;
  };
  const rank = [/^(decline|reject|reject all|decline all|necessary only|only necessary|accept (only )?(necessary|essential)( cookies)?|refuse)/, /^(accept|accept all|allow|allow all|i accept|agree|ok|got it)( cookies)?$/];
  const buttons = Array.from(document.querySelectorAll('button, a, [role="button"]')).filter(isVisible);
  for (const re of rank) {
    for (const el of buttons) {
      const label = (el.innerText || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim().toLowerCase();
      if (label && label.length <= 40 && re.test(label) && inBanner(el)) {
        el.click();
        return label;
      }
    }
  }
  return null;
}
"""
