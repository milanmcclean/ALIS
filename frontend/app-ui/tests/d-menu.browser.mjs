// The composer "+" menu in real Chromium, with each capability active in turn, at a desktop and a narrow
// width: every label on one line, icons and labels on shared columns, the Active indicator in its own
// right-hand column clear of the label, readable contrast, menu inside the window; plus the menu's
// roles and keyboard behaviour. One screenshot per capability and width.
//
// Run:  ALIS_UI_DIR=<app-ui> ALIS_BFF_ROOT=<repo root> ALIS_OUT=<dir> [ALIS_LABEL=x] node tests/d-menu.browser.mjs
import { boot, signIn, must } from './d-lib.mjs'

const t = await boot('menu')
const { rec, url } = t
const WIDTHS = { desktop: { width: 1366, height: 768 }, narrow: { width: 390, height: 700 } }
const CAPS = [
  ['knowledge_qa', 'Grounded Q&A'], ['research', 'Research'], ['checklist_draft', 'Checklist Drafting'],
  ['plan_review', 'Plan Review'], ['document_read', 'Document Extraction'],
]
const PDF = { name: 'set.pdf', mimeType: 'application/pdf', buffer: Buffer.from('%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n') }

async function openMenu(page) {
  if (await page.getByTestId('composer-menu').count() === 0) await page.getByTestId('composer-attach').click()
  await page.getByTestId('composer-menu').waitFor()
  await page.waitForTimeout(550) // the entrance animation settles before anything is measured
}
async function measure(page) {
  return page.evaluate(() => {
    const menu = document.querySelector('[data-testid="composer-menu"]')
    const box = (el) => { const b = el.getBoundingClientRect(); return { top: b.top, bottom: b.bottom, left: b.left, right: b.right, h: b.height, w: b.width } }
    // sRGB contrast of an element's text against the opaque colour painted behind it.
    const rgb = (s) => (s.match(/[\d.]+/g) || []).map(Number)
    const over = (fg, bg) => { const a = fg[3] ?? 1; return [0, 1, 2].map((i) => fg[i] * a + bg[i] * (1 - a)) }
    const backdrop = (el) => {
      const layers = []
      for (let n = el; n; n = n.parentElement) { const c = rgb(getComputedStyle(n).backgroundColor); if (c.length && (c[3] ?? 1) > 0) { layers.push(c); if ((c[3] ?? 1) === 1) break } }
      return layers.reverse().reduce((bg, c) => over(c, bg), [0, 0, 0])
    }
    const lum = (c) => { const [r, g, b] = c.map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4 }); return 0.2126 * r + 0.7152 * g + 0.0722 * b }
    const contrast = (el) => { const bg = backdrop(el); const fg = over(rgb(getComputedStyle(el).color), bg); const [a, b] = [lum(fg), lum(bg)].sort((x, y) => y - x); return (a + 0.05) / (b + 0.05) }
    const rows = [...menu.querySelectorAll('[role="menuitem"], [role="menuitemradio"]')].map((row) => {
      const icon = row.querySelector('svg')
      const label = [...row.querySelectorAll('span')].find((s) => s.textContent.trim() && !s.querySelector('svg') && !/^Active$/.test(s.textContent.trim()))
      const badge = [...row.querySelectorAll('span')].find((s) => /^Active$/.test(s.textContent.trim()) && getComputedStyle(s).visibility !== 'hidden')
      const cs = getComputedStyle(row)
      return {
        id: row.dataset.testid, role: row.getAttribute('role'), checked: row.getAttribute('aria-checked'),
        text: label.textContent.trim(), row: box(row), icon: box(icon), label: box(label),
        labelLineH: parseFloat(getComputedStyle(label).lineHeight) || parseFloat(cs.fontSize) * 1.5,
        padRight: parseFloat(cs.paddingRight), contrast: contrast(label),
        badge: badge ? { ...box(badge), contrast: contrast(badge) } : null,
      }
    })
    const heading = [...menu.querySelectorAll('div')].find((d) => d.textContent.trim() === 'Capability')
    return { menu: box(menu), rows, headingContrast: heading ? contrast(heading) : null, vw: innerWidth, vh: innerHeight,
      role: menu.getAttribute('role'), label: menu.getAttribute('aria-label') }
  })
}
function judge(m, activeId) {
  const caps = m.rows.filter((r) => r.role === 'menuitemradio')
  must(m.role === 'menu' && m.label, 'the menu lost its role or label')
  must(caps.length === CAPS.length, `${caps.length} capability rows, expected ${CAPS.length}`)
  must(m.menu.left >= 0 && m.menu.right <= m.vw && m.menu.top >= 0 && m.menu.bottom <= m.vh, 'the menu leaves the window')
  for (const r of m.rows) {
    must(r.label.h <= r.labelLineH * 1.3, `"${r.text}" wraps onto ${Math.round(r.label.h / r.labelLineH)} lines`)
    must(r.contrast >= 4.5, `"${r.text}" contrast ${r.contrast.toFixed(2)}:1`)
    must(Math.abs((r.icon.top + r.icon.h / 2) - (r.label.top + r.label.h / 2)) <= 1.5, `"${r.text}": icon and label are not centred on one line`)
  }
  const spread = (xs) => Math.max(...xs) - Math.min(...xs)
  must(spread(caps.map((r) => r.row.h)) <= 0.5, `capability rows differ in height (${caps.map((r) => r.row.h).join(', ')})`)
  must(spread(m.rows.map((r) => r.icon.left + r.icon.w / 2)) <= 1, 'icons are not on one centre line')
  must(spread(m.rows.map((r) => r.label.left)) <= 1, 'labels do not start on one column')
  const active = caps.filter((r) => r.checked === 'true')
  if (!activeId) { must(active.length === 0 && caps.every((r) => !r.badge), 'a capability is marked active on the neutral home'); return 'none active' }
  must(active.length === 1 && active[0].id === `composer-menu-mode-${activeId}`, `aria-checked is on ${active.map((r) => r.id).join(',') || 'nothing'}`)
  const a = active[0]
  must(a.badge, 'no Active indicator on the active capability')
  must(caps.filter((r) => r.badge).length === 1, 'more than one Active indicator')
  must(a.badge.left - a.label.right >= 12, `Active sits ${Math.round(a.badge.left - a.label.right)}px from the label`)
  must(Math.abs((a.row.right - a.padRight) - a.badge.right) <= 1, 'Active is not on the right-hand edge of the row')
  must(Math.abs((a.badge.top + a.badge.h / 2) - (a.label.top + a.label.h / 2)) <= 2, 'Active is not centred on the label line')
  must(a.badge.contrast >= 4.5, `Active contrast ${a.badge.contrast.toFixed(2)}:1`)
  must(m.headingContrast >= 4.5, `heading contrast ${m.headingContrast.toFixed(2)}:1`)
  return `menu ${Math.round(m.menu.w)}px wide, rows ${a.row.h}px, Active ${a.badge.contrast.toFixed(1)}:1, gap ${Math.round(a.badge.left - a.label.right)}px`
}
async function shot(page, name) {
  const m = await page.getByTestId('composer-menu').boundingBox()
  const vp = page.viewportSize()
  const x = Math.max(0, m.x - 24), y = Math.max(0, m.y - 16)
  await rec.shot(page, name, { clip: { x, y, width: Math.min(vp.width - x, m.width + 120), height: Math.min(vp.height - y, m.height + 90) } })
}

try {
  const browser = await t.up()
  for (const [vpName, viewport] of Object.entries(WIDTHS)) {
    const ctx = await browser.newContext({ viewport })
    const page = await ctx.newPage()
    rec.watch(page, vpName)
    await signIn(page, url, 'ann')
    await page.getByTestId('composer-attach').waitFor()
    const widths = []

    await rec.check(vpName, 'neutral home: no capability marked active', async () => {
      await openMenu(page)
      const m = await measure(page)
      await shot(page, `${vpName}-0-none`)
      widths.push(m.menu.w)
      return judge(m, null)
    }, page)

    for (const [id, label] of CAPS) {
      await rec.check(vpName, `${label} active: one-line rows, aligned columns, Active in its own column`, async () => {
        await openMenu(page)
        await page.getByTestId(`composer-menu-mode-${id}`).click()
        if (id === 'checklist_draft') {
          // Checklist Drafting has no composer until its conversation starts; an upload starts it.
          await page.getByTestId('checklist-entry').waitFor({ timeout: 10000 })
          await page.locator('[data-testid=checklist-entry] input[type=file]').setInputFiles(PDF)
          await page.getByText('Uploaded set.pdf').first().waitFor({ timeout: 20000 })
        }
        await page.getByTestId('composer-attach').waitFor({ timeout: 10000 })
        await openMenu(page)
        const m = await measure(page)
        await shot(page, `${vpName}-${id}`)
        const detail = judge(m, id)
        widths.push(m.menu.w)
        await page.keyboard.press('Escape')
        return detail
      }, page)
    }
    await rec.check(vpName, 'the menu keeps one width whichever capability is active', async () => {
      must(widths.length === CAPS.length + 1, `only ${widths.length} of ${CAPS.length + 1} states were measured`)
      must(Math.max(...widths) - Math.min(...widths) <= 1, `menu width varies: ${widths.map(Math.round).join(', ')}px`)
      return `${Math.round(widths[0])}px`
    })

    if (vpName === 'desktop') {
      await rec.check('keyboard', 'arrows, Home/End, Escape and Tab; click outside closes', async () => {
        const trigger = page.getByTestId('composer-attach')
        const focusedId = () => page.evaluate(() => document.activeElement?.dataset?.testid || document.activeElement?.tagName)
        if (await page.getByTestId('composer-menu').count()) await page.keyboard.press('Escape')
        await trigger.focus()
        await page.keyboard.press('ArrowDown')
        await page.getByTestId('composer-menu').waitFor()
        must(await trigger.getAttribute('aria-expanded') === 'true', 'aria-expanded not set')
        must(await focusedId() === 'composer-menu-upload', `ArrowDown opened on ${await focusedId()}`)
        await page.keyboard.press('ArrowDown')
        must(await focusedId() === `composer-menu-mode-${CAPS[0][0]}`, 'ArrowDown did not move to the first capability')
        await page.keyboard.press('ArrowUp'); await page.keyboard.press('ArrowUp')
        must(await focusedId() === `composer-menu-mode-${CAPS.at(-1)[0]}`, 'ArrowUp did not wrap to the last item')
        await page.keyboard.press('Home')
        must(await focusedId() === 'composer-menu-upload', 'Home did not go to the first item')
        await page.keyboard.press('End')
        must(await focusedId() === `composer-menu-mode-${CAPS.at(-1)[0]}`, 'End did not go to the last item')
        await page.keyboard.press('Escape')
        must(await page.getByTestId('composer-menu').count() === 0, 'Escape did not close the menu')
        must(await focusedId() === 'composer-attach', 'Escape did not return focus to the "+" button')
        await page.keyboard.press('Enter')
        await page.getByTestId('composer-menu').waitFor()
        await page.keyboard.press('Tab')
        must(await page.getByTestId('composer-menu').count() === 0, 'Tab did not close the menu')
        must(await page.evaluate(() => document.activeElement?.getAttribute('aria-label')) === 'Message', 'Tab did not move on to the message field')
        await trigger.click()
        await page.getByTestId('composer-menu').waitFor()
        await page.mouse.click(700, 120)
        must(await page.getByTestId('composer-menu').count() === 0, 'a click outside did not close the menu')
        await page.locator('textarea[aria-label="Message"]').fill('still typing')
        must(await page.locator('textarea[aria-label="Message"]').inputValue() === 'still typing', 'text entry broken after the menu')
      }, page)
    }
    await ctx.close()
  }
} finally {
  await t.down()
}
t.finish()
