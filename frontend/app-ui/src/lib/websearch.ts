// Web-search display helpers. Web content is UNTRUSTED: it is rendered as
// sanitized PLAIN TEXT, links shown but NOT auto-actionable. The real XSS guarantee is that the
// component renders via React text nodes (auto-escaped) and never `dangerouslySetInnerHTML`;
// these helpers are defense-in-depth (strip control chars, cap length, format inert citations).

export interface WebCitation {
  url: string
  title?: string
}

export interface WebSearchMaterial {
  summary: string
  citations: WebCitation[]
  // Always true for web-search material — it is never organization-authoritative.
  untrusted: true
}

// Built from a string so no literal control chars live in source. Strips C0 + DEL.
const CONTROL_CHARS = new RegExp('[\\u0000-\\u001F\\u007F]', 'g')

// Collapse control characters and cap length. (React already escapes markup in text children;
// this just keeps rendered text tidy/bounded — it does NOT make raw HTML "safe to inject",
// because we never inject HTML at all.)
export function toDisplayText(s: string, max = 4000): string {
  const cleaned = (s ?? '').replace(CONTROL_CHARS, ' ')
  return cleaned.length > max ? cleaned.slice(0, max) + '…' : cleaned
}

// A citation is shown as its URL text — NOT an active link. We never emit <a href> for untrusted
// web URLs (no auto-navigation / click-driven request). Returns the display string only.
export function citationDisplay(c: WebCitation): string {
  const url = toDisplayText(c.url ?? '', 200)
  return c.title ? `${toDisplayText(c.title, 120)} — ${url}` : url
}
