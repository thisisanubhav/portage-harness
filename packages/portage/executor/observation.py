"""Compact page observation.

Raw HTML is too big to feed an LLM every step. We produce a short, numbered
list of interactive + landmark elements: role, accessible name, and whatever
attribute matters (href, value, state).
"""
from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from playwright.async_api import Page


_JS_SNAPSHOT = r"""
() => {
  const SELECTORS = [
    'a[href]', 'button', 'input:not([type=hidden])', 'textarea', 'select',
    '[role=button]', '[role=link]', '[role=textbox]',
    'h1', 'h2', 'h3', 'form', 'table', '[role=dialog]', 'canvas',
  ];
  const nodes = Array.from(document.querySelectorAll(SELECTORS.join(',')));
  const seen = new Set();
  const out = [];
  function nameOf(el) {
    return (
      el.getAttribute('aria-label') ||
      el.getAttribute('aria-labelledby') &&
        (document.getElementById(el.getAttribute('aria-labelledby'))?.innerText || '').trim() ||
      el.getAttribute('alt') ||
      (el.innerText || el.textContent || '').trim().replace(/\s+/g, ' ').slice(0, 120) ||
      el.getAttribute('placeholder') || el.getAttribute('title') || el.name || ''
    );
  }
  function roleOf(el) {
    const r = el.getAttribute('role');
    if (r) return r;
    const t = el.tagName.toLowerCase();
    if (t === 'a') return 'link';
    if (t === 'button') return 'button';
    if (t === 'input') {
      const type = (el.type || 'text').toLowerCase();
      if (type === 'submit' || type === 'button') return 'button';
      if (type === 'checkbox') return 'checkbox';
      if (type === 'radio') return 'radio';
      return 'textbox';
    }
    if (t === 'textarea') return 'textbox';
    if (t === 'select') return 'combobox';
    if (t === 'h1' || t === 'h2' || t === 'h3') return 'heading';
    if (t === 'table') return 'table';
    if (t === 'form') return 'form';
    return t;
  }
  function isVisible(el) {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  }
  for (const el of nodes) {
    if (!isVisible(el)) continue;
    const key = el;
    if (seen.has(key)) continue;
    seen.add(key);
    const role = roleOf(el);
    const name = nameOf(el);
    const extra = {};
    if (el.tagName === 'A') extra.href = el.getAttribute('href') || '';
    if (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT') {
      extra.value = (el.value || '').slice(0, 80);
      if (el.required) extra.required = true;
      extra.type = (el.type || '').toLowerCase();
    }
    out.push({ role, name, ...extra });
    if (out.length >= 200) break;
  }
  return {
    title: document.title,
    url: location.href,
    nodes: out,
  };
}
"""


def format_snapshot(snap: dict) -> str:
    """Render the JS snapshot as a compact numbered list."""
    lines: list[str] = []
    for i, n in enumerate(snap.get("nodes", []), start=1):
        role = n.get("role", "")
        name = n.get("name", "") or ""
        if len(name) > 100:
            name = name[:97] + "…"
        parts = [f"[{i}]", role]
        if name:
            parts.append(f'"{name}"')
        if n.get("href"):
            parts.append(f"→{n['href']}")
        if "value" in n:
            val = n["value"]
            parts.append(f"value={val!r}" if val else "value=''")
        if n.get("type") and n["type"] not in ("", "text", "submit"):
            parts.append(f"type={n['type']}")
        if n.get("required"):
            parts.append("required")
        lines.append(" ".join(parts))
    header = f"url={snap.get('url','')} title={snap.get('title','')!r}"
    return header + "\n" + "\n".join(lines)


async def snapshot_page(page: Page) -> tuple[str, dict]:
    """Return (formatted_string, raw_dict)."""
    raw = await page.evaluate(_JS_SNAPSHOT)
    return format_snapshot(raw), raw
