// Renders an UNTRUSTED web-search result. XSS-safe BY CONSTRUCTION:
//   * the summary is a React TEXT child (auto-escaped) — never dangerouslySetInnerHTML;
//   * citations are shown as URL TEXT, NOT <a href> — no auto-navigation / click-driven request;
//   * an explicit "WEB · UNTRUSTED" provenance badge — web content is citable, not authoritative.
// A "Copy" affordance is the only action (a safe local clipboard write).
import { useState } from 'react'
import { citationDisplay, toDisplayText, type WebSearchMaterial } from '../lib/websearch'

export function WebSearchResult({ material }: { material: WebSearchMaterial }) {
  return (
    <div
      data-testid="web-search-result"
      className="rounded-lg border border-line bg-paper-2/40 p-4 flex flex-col gap-3"
    >
      <div className="flex items-center gap-2">
        <span className="label-caps text-ink-3 border border-line rounded-full px-2 py-0.5 !tracking-wide1">
          Web · Untrusted
        </span>
        <span className="text-caption text-ink-3">cited; not organization-authoritative</span>
      </div>

      {/* summary as a plain TEXT node — React escapes any markup; we never inject HTML */}
      <p className="text-[0.95rem] text-ink-2 leading-relaxed whitespace-pre-wrap">
        {toDisplayText(material.summary)}
      </p>

      {material.citations.length > 0 && (
        <div className="flex flex-col gap-1.5 pt-1 border-t border-line-soft">
          <div className="label-caps">Sources</div>
          {material.citations.map((c, i) => (
            <Citation key={`${c.url}-${i}`} text={citationDisplay(c)} url={c.url} />
          ))}
        </div>
      )}
    </div>
  )
}

// A source shown as inert TEXT (not a link). The only action is copy-to-clipboard — never
// auto-navigation. Rendered as <span>, so there is no href to click through.
function Citation({ text, url }: { text: string; url: string }) {
  const [copied, setCopied] = useState(false)
  return (
    <div className="flex items-center gap-2 group/cite">
      <span className="text-caption text-ink-3 truncate" title={text}>
        {text}
      </span>
      <button
        onClick={() => {
          navigator.clipboard?.writeText(url).then(() => {
            setCopied(true)
            window.setTimeout(() => setCopied(false), 1200)
          })
        }}
        aria-label={`Copy source URL: ${text}`}
        className="shrink-0 text-micro text-ink-3 hover:text-ink opacity-0 group-hover/cite:opacity-100
                   focus:opacity-100 transition-opacity focus-quiet"
      >
        {copied ? 'Copied' : 'Copy'}
      </button>
    </div>
  )
}
