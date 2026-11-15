// The message composer in real Chromium: it starts compact, grows with typed and pasted text up to a
// maximum height, then scrolls inside itself with the caret in view, and shrinks again after a send or a
// clear. Heights and scroll offsets are measured from the rendered elements, and each state is captured
// as a screenshot. Also pins the keyboard contract (Enter sends, Shift+Enter breaks the line, Enter
// during IME composition does neither), recovery after a failed request, and draft preservation.
//
// Run:  ALIS_UI_DIR=<app-ui> ALIS_BFF_ROOT=<repo root> ALIS_OUT=<dir> [ALIS_LABEL=x] node tests/d-composer.browser.mjs
import { boot, signIn, must } from './d-lib.mjs'

const t = await boot('composer')
const { rec, url } = t
const DESKTOP = { width: 1366, height: 768 }
const NARROW = { width: 390, height: 700 }

const PARAGRAPH = 'Please compare the coordination notes on the reflected ceiling plan against the low-voltage '
  + 'schedule and list every device that appears on one but not the other, including the sheet reference, '
  + 'the room name, the device type and the mounting height, and say where the two documents disagree '
  + 'about quantity so that I can raise each one with the consultant before the next coordination meeting.'
// The resize check needs a draft that stays below the height cap after the window narrows, whatever the
// platform's fonts (a wider fallback font wraps PARAGRAPH onto the cap at 640px). The cap itself is checked
// by the long-paste and maximum-height checks.
const RESIZE_TEXT = 'Please compare the coordination notes on the reflected ceiling plan against the low-voltage '
  + 'schedule and list every device that appears on one but not the other, with its sheet and room.'
const LONG = Array.from({ length: 24 }, (_, i) =>
  `Paragraph ${i + 1}: confirm the conduit route, the device count and the mounting height shown for area ${i + 1}.`).join('\n\n')

// What the composer looks like right now.
async function geo(page) {
  return page.evaluate(() => {
    const ta = document.querySelector('textarea[aria-label="Message"]')
    const plus = document.querySelector('[data-testid="composer-attach"]')
    const send = [...document.querySelectorAll('button')].find((b) => /^(Send|Sending|Uploading)$/.test(b.textContent.trim()))
    const frame = ta.parentElement
    const r = (el) => { const b = el.getBoundingClientRect(); return { top: b.top, bottom: b.bottom, left: b.left, right: b.right, h: b.height, w: b.width } }
    const cs = getComputedStyle(ta)
    return {
      value: ta.value, h: r(ta).h, clientH: ta.clientHeight, scrollH: ta.scrollHeight, scrollTop: ta.scrollTop,
      maxScroll: ta.scrollHeight - ta.clientHeight, lineH: parseFloat(cs.lineHeight), overflowY: cs.overflowY,
      cap: parseFloat(cs.maxHeight),
      ta: r(ta), plus: r(plus), send: r(send), frame: r(frame), vw: innerWidth, vh: innerHeight,
      pageOverflowX: document.scrollingElement.scrollWidth - innerWidth,
      sendDisabled: send.disabled, focused: document.activeElement === ta,
    }
  })
}
// "+" and Send stay inside the composer frame and the window, pinned to the same bottom edge.
function controlsOk(g, base) {
  for (const [name, b] of [['"+"', g.plus], ['Send', g.send]]) {
    must(b.w > 0 && b.h > 0, `${name} has no size`)
    must(b.top >= g.frame.top - 0.5 && b.bottom <= g.frame.bottom + 0.5, `${name} leaves the composer frame`)
    must(b.left >= 0 && b.right <= g.vw + 0.5 && b.top >= 0 && b.bottom <= g.vh + 0.5, `${name} is outside the window`)
  }
  if (base) {
    const d1 = Math.abs((g.frame.bottom - g.plus.bottom) - (base.frame.bottom - base.plus.bottom))
    const d2 = Math.abs((g.frame.bottom - g.send.bottom) - (base.frame.bottom - base.send.bottom))
    must(d1 <= 1 && d2 <= 1, `controls moved off the bottom edge (plus ${d1.toFixed(1)}px, send ${d2.toFixed(1)}px)`)
  }
  must(g.plus.right <= g.ta.left + 0.5 && g.ta.right <= g.send.left + 0.5, 'controls overlap the text')
}
const heard = (page) => page.getByText(/^Heard:/).count()
const ta = (page) => page.locator('textarea[aria-label="Message"]')
async function clear(page) {
  await ta(page).fill('')
  await page.waitForTimeout(80)
}
async function paste(page, text) {
  await ta(page).focus()
  await page.evaluate((v) => navigator.clipboard.writeText(v), text)
  await page.keyboard.press('ControlOrMeta+V')
  await page.waitForTimeout(150)
}

try {
  const browser = await t.up()
  const ctx = await browser.newContext({ viewport: DESKTOP, permissions: ['clipboard-read', 'clipboard-write'] })
  const page = await ctx.newPage()
  rec.watch(page, 'ann')
  await signIn(page, url, 'ann')
  await ta(page).waitFor({ state: 'visible' })
  let base

  await rec.check('grow', 'one line: compact single-line field', async () => {
    await ta(page).click()
    await page.keyboard.type('What is the riser count on sheet A1?')
    base = await geo(page)
    await rec.shot(page, '01-one-line')
    must(base.h <= base.lineH + 14, `one-line height ${base.h}px is not compact (line ${base.lineH}px)`)
    must(base.maxScroll <= 1 && base.scrollTop === 0, 'one line already scrolls')
    controlsOk(base)
    return `height ${base.h}px, line ${base.lineH}px`
  }, page)

  await rec.check('grow', 'three lines (Shift+Enter): grows by two lines, nothing hidden, not sent', async () => {
    await clear(page)
    await ta(page).click()
    await page.keyboard.type('First line')
    await page.keyboard.press('Shift+Enter')
    await page.keyboard.type('Second line')
    await page.keyboard.press('Shift+Enter')
    await page.keyboard.type('Third line')
    const g = await geo(page)
    await rec.shot(page, '02-three-lines')
    must(g.value === 'First line\nSecond line\nThird line', `value is ${JSON.stringify(g.value)}`)
    must(await heard(page) === 0, 'Shift+Enter sent the message')
    must(Math.abs(g.h - (base.h + 2 * g.lineH)) <= 2, `height ${g.h}px, expected about ${base.h + 2 * g.lineH}px for three lines`)
    must(g.maxScroll <= 1 && g.scrollTop === 0, `text is clipped: ${g.maxScroll}px hidden, scrollTop ${g.scrollTop}`)
    controlsOk(g, base)
    return `height ${g.h}px`
  }, page)

  await rec.check('grow', 'paragraph: every wrapped line is visible from the first word', async () => {
    await clear(page)
    await ta(page).click()
    await page.keyboard.type(PARAGRAPH)
    const g = await geo(page)
    await rec.shot(page, '03-paragraph')
    must(g.h >= base.h + 2 * g.lineH - 2, `height ${g.h}px did not grow for a wrapped paragraph`)
    must(g.maxScroll <= 1 && g.scrollTop === 0, `paragraph is clipped: ${g.maxScroll}px hidden, scrollTop ${g.scrollTop}`)
    controlsOk(g, base)
    return `height ${g.h}px for ${Math.round(g.scrollH / g.lineH)} lines`
  }, page)

  let maxH
  await rec.check('grow', 'long paste: stops at the maximum height, keeps the caret in view, not sent', async () => {
    await clear(page)
    await paste(page, LONG)
    const g = await geo(page)
    await rec.shot(page, '04-long-paste')
    must(g.value === LONG, 'pasted text was altered (paragraph breaks lost?)')
    must(await heard(page) === 0, 'pasting text with line breaks sent the message')
    maxH = g.h
    must(g.h >= base.h + 5 * g.lineH, `height ${g.h}px: the field did not grow to a useful maximum`)
    must(g.h <= Math.min(260, 0.42 * g.vh), `height ${g.h}px exceeds a sensible maximum for a ${g.vh}px window`)
    must(g.maxScroll > g.lineH, 'long text does not scroll inside the field')
    must(g.maxScroll - g.scrollTop <= 2, `caret (at the end) is not in view: ${g.maxScroll - g.scrollTop}px below the fold`)
    controlsOk(g, base)
    return `height ${g.h}px, ${g.maxScroll}px scrollable`
  }, page)

  await rec.check('scroll', 'at maximum height: scrolls to the beginning and edits there without jumping', async () => {
    await ta(page).evaluate((el) => { el.scrollTop = 0; el.setSelectionRange(0, 0) })
    await page.keyboard.type('START ')
    const g = await geo(page)
    await rec.shot(page, '05-scrolled-to-start')
    must(g.value.startsWith('START Paragraph 1:'), 'typing at the beginning went elsewhere')
    must(g.scrollTop <= 1, `editing the first line scrolled it out of view (scrollTop ${g.scrollTop})`)
    must(Math.abs(g.h - maxH) <= 1, `height changed while editing at maximum (${g.h}px vs ${maxH}px)`)
    await ta(page).evaluate((el) => { el.setSelectionRange(el.value.length, el.value.length) })
    await page.keyboard.type(' END')
    const e = await geo(page)
    must(e.maxScroll - e.scrollTop <= 2, 'typing at the end did not bring the caret into view')
    return `scrollTop ${g.scrollTop} at the start, ${e.scrollTop}/${e.maxScroll} at the end`
  }, page)

  await rec.check('shrink', 'clearing the text returns to one line', async () => {
    await ta(page).press('ControlOrMeta+A')
    await page.keyboard.press('Backspace')
    await page.waitForTimeout(80)
    const g = await geo(page)
    must(g.value === '', 'not cleared')
    must(Math.abs(g.h - base.h) <= 1, `height ${g.h}px after clearing, expected ${base.h}px`)
    controlsOk(g, base)
  }, page)

  await rec.check('shrink', 'Enter sends, paragraph breaks survive, and the field returns to one line', async () => {
    await paste(page, 'Alpha paragraph one.\n\nBeta paragraph two.\n\nGamma paragraph three.')
    const before = await geo(page)
    must(before.h >= base.h + 3 * before.lineH, 'did not grow before the send')
    await page.keyboard.press('Enter')
    await page.getByText(/^Heard:/).first().waitFor({ timeout: 15000 })
    await page.waitForTimeout(200)
    const g = await geo(page)
    await rec.shot(page, '06-after-send')
    must(g.value === '', 'draft not cleared after the send')
    must(Math.abs(g.h - base.h) <= 1, `height ${g.h}px after the send, expected ${base.h}px`)
    const sent = await page.locator('p.whitespace-pre-wrap', { hasText: 'Alpha paragraph one.' }).first().innerText()
    must(sent.includes('Alpha paragraph one.\n\nBeta paragraph two.\n\nGamma paragraph three.'), `sent text lost its paragraph breaks: ${JSON.stringify(sent)}`)
    controlsOk(g, base)
  }, page)

  await rec.check('resize', 'window resize: re-fits to the new wrapping in both directions', async () => { try {
    await page.getByTestId('nav-new-conversation').click()
    await ta(page).click()
    await page.keyboard.type(RESIZE_TEXT)
    const wide = await geo(page)
    await page.setViewportSize({ width: 640, height: 768 })
    await page.waitForTimeout(500)
    const small = await geo(page)
    await rec.shot(page, '07-resized-narrower')
    must(small.ta.w < wide.ta.w - 40, 'the text column did not get narrower')
    must(small.scrollH < small.cap, `test text reached the ${small.cap}px cap on this platform's fonts; it must stay below it`)
    must(small.maxScroll <= 1 && small.scrollTop === 0, `after narrowing, ${small.maxScroll}px of the paragraph is hidden`)
    must(small.h > wide.h + small.lineH - 2, `height ${small.h}px did not grow for the narrower column (was ${wide.h}px)`)
    controlsOk(small)
    await page.setViewportSize(DESKTOP)
    await page.waitForTimeout(500)
    const back = await geo(page)
    must(Math.abs(back.h - wide.h) <= 1, `height ${back.h}px after widening again, expected ${wide.h}px`)
    return `${wide.h}px -> ${small.h}px -> ${back.h}px`
  } finally {
    // A failure above must not leave the next checks in a narrow window.
    await page.setViewportSize(DESKTOP)
    await page.waitForTimeout(500)
  } }, page)

  await rec.check('draft', 'draft and its height survive the "+" menu, a dialog and a sidebar collapse', async () => { try {
    const before = await geo(page)
    await page.getByTestId('composer-attach').click()
    await page.getByTestId('composer-menu').waitFor()
    await page.keyboard.press('Escape')
    await page.getByTestId('nav-connectors').click()
    await page.getByTestId('connectors-modal').waitFor()
    await page.keyboard.press('Escape')
    await page.getByTestId('connectors-modal').waitFor({ state: 'detached' })
    await page.getByTitle('Collapse sidebar').click()
    await page.waitForTimeout(600)
    const g = await geo(page)
    must(g.value === RESIZE_TEXT, 'draft was lost')
    must(g.maxScroll <= 1, `after the sidebar collapsed, ${g.maxScroll}px of the draft is hidden`)
    must(g.h <= before.h + 1, 'height did not follow the wider column')
    await page.getByTitle('Expand sidebar').first().click()
    await page.waitForTimeout(600)
    const again = await geo(page)
    must(Math.abs(again.h - before.h) <= 1 && again.maxScroll <= 1, 'height did not return after the sidebar expanded')
  } finally {
    await page.keyboard.press('Escape')
    await clear(page)
  } }, page)

  await rec.check('keyboard', 'Enter on an empty draft sends nothing; Tab reaches Send', async () => {
    const n = await heard(page)
    await ta(page).click()
    await page.keyboard.press('Enter')
    await page.waitForTimeout(300)
    const g = await geo(page)
    must(g.value === '' && await heard(page) === n, 'Enter on an empty draft did something')
    must(Math.abs(g.h - base.h) <= 1, 'Enter on an empty draft changed the height')
    await page.keyboard.type('x')
    await page.keyboard.press('Tab')
    const label = await page.evaluate(() => document.activeElement?.textContent?.trim())
    must(label === 'Send', `Tab from the message field focused "${label}", expected Send`)
    await clear(page)
  }, page)

  await rec.check('ime', 'Enter that confirms an IME composition neither sends nor loses the text', async () => {
    const n = await heard(page)
    await ta(page).click()
    const cdp = await ctx.newCDPSession(page)
    await cdp.send('Input.imeSetComposition', { text: 'にほんご', selectionStart: 4, selectionEnd: 4 })
    // The key event a browser delivers for the Enter that commits a composition: isComposing, keyCode 229.
    const prevented = await ta(page).evaluate((el) => {
      const ev = new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 229, isComposing: true, bubbles: true, cancelable: true })
      el.dispatchEvent(ev)
      return ev.defaultPrevented
    })
    await page.waitForTimeout(300)
    must(await heard(page) === n, 'Enter during composition sent the message')
    must((await geo(page)).value.includes('にほんご'), 'composition text was lost')
    must(!prevented, 'the composing Enter was swallowed, so the IME cannot commit with it')
    // Safari reports the committing Enter after compositionend, as keyCode 229 without isComposing.
    await ta(page).evaluate((el) => {
      el.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', code: 'Enter', keyCode: 229, bubbles: true, cancelable: true }))
    })
    await page.waitForTimeout(300)
    must(await heard(page) === n, 'a keyCode-229 Enter sent the message')
    await cdp.send('Input.insertText', { text: '日本語' })
    await page.waitForTimeout(100)
    const g = await geo(page)
    await rec.shot(page, '08-ime-committed')
    must(g.value === '日本語', `after commit the draft is ${JSON.stringify(g.value)}`)
    await page.keyboard.press('Enter')
    await page.getByText('Heard: 日本語').waitFor({ timeout: 15000 })
    await cdp.detach()
  }, page)

  await rec.check('failure', 'after a failed request the composer is usable, compact, and grows again', async () => {
    await page.getByTestId('nav-new-conversation').click()
    rec.induced(true)
    await paste(page, 'FAIL_ORCH please\n\nwith a second paragraph')
    await page.keyboard.press('Enter')
    await page.getByText(/orchestrator is unavailable|orchestrator unavailable/i).first().waitFor({ timeout: 15000 })
    rec.induced(false)
    await page.waitForTimeout(200)
    const g = await geo(page)
    await rec.shot(page, '09-after-failed-send')
    must(await ta(page).isEnabled(), 'composer disabled after the failure')
    must(Math.abs(g.h - base.h) <= 1, `height ${g.h}px after the failed send, expected ${base.h}px`)
    await ta(page).click()
    await page.keyboard.type('Second attempt')
    await page.keyboard.press('Shift+Enter')
    await page.keyboard.type('after the failure')
    const grown = await geo(page)
    must(Math.abs(grown.h - (base.h + grown.lineH)) <= 2, `did not grow after the failure (${grown.h}px)`)
    must(!grown.sendDisabled, 'Send disabled after the failure')
    await page.keyboard.press('Enter')
    await page.getByText(/Heard: Second attempt/).waitFor({ timeout: 15000 })
    await page.waitForTimeout(200)
    must(Math.abs((await geo(page)).h - base.h) <= 1, 'did not shrink after the recovery send')
  }, page)

  await rec.check('narrow', 'narrow window: compact, grows, caps below half the window, controls stay on screen', async () => {
    await page.setViewportSize(NARROW)
    await page.waitForTimeout(500)
    await page.getByTitle('New conversation').first().click().catch(() => {})
    await ta(page).click()
    await page.keyboard.type('Short question?')
    const one = await geo(page)
    await rec.shot(page, '10-narrow-one-line')
    must(one.h <= one.lineH + 14, `narrow one-line height ${one.h}px is not compact`)
    controlsOk(one)
    await clear(page)
    await ta(page).click()
    await page.keyboard.type(PARAGRAPH.slice(0, 90))
    const para = await geo(page)
    await rec.shot(page, '10-narrow-paragraph')
    must(para.h >= one.h + 2 * para.lineH - 2 && para.maxScroll <= 1 && para.scrollTop === 0, `narrow paragraph is clipped (height ${para.h}px, ${para.maxScroll}px hidden)`)
    controlsOk(para, one)
    await clear(page)
    await paste(page, LONG)
    const g = await geo(page)
    await rec.shot(page, '10-narrow-long-paste')
    must(g.h >= one.h + 5 * g.lineH, `narrow maximum ${g.h}px is too small to edit a long prompt`)
    must(g.h <= 0.42 * g.vh, `narrow maximum ${g.h}px takes more than 42% of a ${g.vh}px window`)
    must(g.maxScroll - g.scrollTop <= 2, 'caret not in view after a long paste')
    must(g.pageOverflowX <= 1, `page is ${g.pageOverflowX}px wider than the window`)
    controlsOk(g, one)
    return `one line ${one.h}px, maximum ${g.h}px of ${g.vh}px`
  }, page)

  await rec.check('narrow', 'short window: the maximum follows the window height', async () => {
    await page.setViewportSize({ width: 900, height: 420 })
    await page.waitForTimeout(500)
    const g = await geo(page)
    await rec.shot(page, '11-short-window')
    must(g.h <= 0.42 * g.vh, `maximum ${g.h}px in a ${g.vh}px-tall window`)
    must(g.h >= 3 * g.lineH, `maximum ${g.h}px is too small`)
    controlsOk(g)
    return `maximum ${g.h}px of ${g.vh}px`
  }, page)

  await ctx.close()
} finally {
  await t.down()
}
t.finish()
