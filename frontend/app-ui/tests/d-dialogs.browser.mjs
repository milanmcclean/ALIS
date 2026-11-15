// The Account and Connectors dialogs in real Chromium against the real BFF on a disposable database.
//
// Account: the identity block labels its fields and never shows the same string twice unexplained (an
// account registered by email has username == email); name, email and password changes still work.
// Connectors: with external AI providers turned off (the harness default, as in production) the
// explanation is given once, nothing is repeated between the intro boxes, and the stored-secrets section
// stays, says what each entry is, and removes only what the user removes.
//
// Run:  ALIS_UI_DIR=<app-ui> ALIS_BFF_ROOT=<repo root> ALIS_OUT=<dir> [ALIS_LABEL=x] node tests/d-dialogs.browser.mjs
import { boot, signIn, must, PW } from './d-lib.mjs'

const t = await boot('dialogs')
const { rec, url, api } = t
const DESKTOP = { width: 1366, height: 768 }
const NARROW = { width: 390, height: 700 }
const MEMBER_EMAIL = 'casey.member@example.com'

const count = (hay, needle) => hay.split(needle).length - 1
async function openAccount(page) {
  await page.getByTestId('nav-profile').first().click()
  await page.getByTestId('profile-panel').waitFor()
  await page.waitForTimeout(800) // the dialog's entrance animation
}
async function identity(page) {
  const block = page.getByTestId('profile-identity')
  if (await block.count()) return (await block.innerText()).trim()
  // Builds without the identity block: everything above the first rule of the panel.
  return page.getByTestId('profile-panel').evaluate((panel) => {
    const out = []
    for (const el of panel.children) { if (el.classList.contains('section-rule')) break; out.push(el.innerText.trim()) }
    return out.join('\n')
  })
}
async function panelShot(page, name) {
  const panel = page.locator('[data-testid=profile-panel], [data-testid=connectors-panel]').first()
  const b = await panel.boundingBox()
  await rec.shot(page, name, { clip: { x: Math.max(0, b.x - 12), y: Math.max(0, b.y - 12), width: b.width + 24, height: Math.min(b.height + 24, page.viewportSize().height - Math.max(0, b.y - 12)) } })
}

try {
  const browser = await t.up()
  const admin = await t.login('admin')
  must(admin?.token, 'admin sign-in failed')
  // A member who registered with an organization email (username == email).
  must((await api('/api/admin/roster', admin.token, { method: 'POST', body: JSON.stringify({ email: MEMBER_EMAIL, display_name: 'Casey Member', role: 'member' }) })).status === 200, 'could not add the roster entry')
  const reg = await api('/api/auth/register', null, { method: 'POST', body: JSON.stringify({ email: MEMBER_EMAIL, password: PW, display_name: 'Casey Member' }) })
  must(reg.status === 200 && reg.body.user.username === MEMBER_EMAIL, `registration: ${reg.status} ${JSON.stringify(reg.body)}`)
  // An account with a sign-in name and no email.
  must((await api('/api/admin/users', admin.token, { method: 'POST', body: JSON.stringify({ username: 'drew', password: PW, display_name: 'Drew' }) })).status === 201, 'could not create the no-email account')

  // ── Account ────────────────────────────────────────────────────────────────────────────────────────
  for (const [vpName, viewport] of [['desktop', DESKTOP], ['narrow', NARROW]]) {
    const ctx = await browser.newContext({ viewport })
    const page = await ctx.newPage()
    rec.watch(page, `member-${vpName}`)
    await signIn(page, url, MEMBER_EMAIL)
    await rec.check('account', `${vpName}: registered by email — the address is shown once, as email and username`, async () => {
      await openAccount(page)
      const text = await identity(page)
      await panelShot(page, `account-email-member-${vpName}`)
      const n = count(text, MEMBER_EMAIL)
      must(n === 1, `the address appears ${n} times under the name: ${JSON.stringify(text)}`)
      must(/Email/.test(text) && /also your username/i.test(text), `the single address is not explained as both: ${JSON.stringify(text)}`)
      must(/Member/.test(text) && !/Administrator/.test(text), 'role is not shown as Member')
      must(await page.getByTestId('profile-panel').getByText(/admin console/i).count() === 0 && await page.locator('[data-testid^="admin-"]').count() === 0, 'admin controls in a member account dialog')
      const over = await page.getByTestId('profile-panel').evaluate((el) => el.scrollWidth - el.clientWidth)
      must(over <= 1, `the dialog scrolls sideways by ${over}px`)
      return JSON.stringify(text)
    }, page)
    await ctx.close()
  }

  {
    const ctx = await browser.newContext({ viewport: DESKTOP })
    const page = await ctx.newPage()
    rec.watch(page, 'ann')
    await signIn(page, url, 'ann')
    await rec.check('account', 'distinct username and email: both shown, each labelled', async () => {
      await openAccount(page)
      const text = await identity(page)
      await panelShot(page, 'account-distinct-fields')
      must(/Username\s*\n?\s*ann\b/.test(text), `username is not labelled: ${JSON.stringify(text)}`)
      must(/Email\s*\n?\s*ann@example\.com/.test(text), `email is not labelled: ${JSON.stringify(text)}`)
      return JSON.stringify(text)
    }, page)
    await rec.check('account', 'name, email and password changes still work', async () => {
      await page.getByTestId('profile-display-name').fill('Ann Example')
      await page.getByTestId('profile-request-name').click()
      await page.getByText('Name change submitted for approval.').waitFor({ timeout: 8000 })
      await page.getByTestId('profile-email').last().fill('ann.new@example.com')
      await page.getByTestId('profile-request-email').click()
      await page.getByText('Email change submitted for approval.').waitFor({ timeout: 8000 })
      const requests = await page.getByTestId('profile-requests').innerText()
      must(/Name → Ann Example/.test(requests) && /Email → ann\.new@example\.com/.test(requests), `requests list: ${JSON.stringify(requests)}`)
      must(count(requests, 'Waiting for approval') === 2, 'requests are not shown as waiting')
      const mine = (await api('/api/me/account-requests', (await t.login('ann')).token)).body.requests
      must(mine.length === 2, `the server holds ${mine.length} requests`)
      await page.getByTestId('profile-current-password').fill(PW)
      await page.getByTestId('profile-new-password').fill('another-correct-horse-9')
      await page.getByTestId('profile-change-password').click()
      await page.getByText('Password changed. Other sessions on this account have ended.').waitFor({ timeout: 8000 })
      const relog = await api('/api/auth/login', null, { method: 'POST', body: JSON.stringify({ username: 'ann', password: 'another-correct-horse-9' }) })
      must(relog.status === 200, 'the new password does not sign in')
      // put the shared test password back for anything that follows
      const back = await api('/api/me/password', relog.body.token, { method: 'POST', body: JSON.stringify({ current: 'another-correct-horse-9', new_password: PW }) })
      return `requests ${mine.length}; password restore ${back.status}`
    }, page)
    await ctx.close()
  }

  {
    const ctx = await browser.newContext({ viewport: DESKTOP })
    const page = await ctx.newPage()
    rec.watch(page, 'drew')
    await signIn(page, url, 'drew')
    await rec.check('account', 'no email on the account: username labelled, email stated as none', async () => {
      await openAccount(page)
      const text = await identity(page)
      await panelShot(page, 'account-no-email')
      must(/Username\s*\n?\s*drew\b/.test(text), `username is not labelled: ${JSON.stringify(text)}`)
      must(/Email\s*\n?\s*None on this account/.test(text), `missing email is not stated: ${JSON.stringify(text)}`)
      return JSON.stringify(text)
    }, page)
    await ctx.close()
  }

  // ── Connectors ─────────────────────────────────────────────────────────────────────────────────────
  // The three kinds of entry the one encrypted store holds, written through the user's own API.
  const ben = await t.login('ben')
  for (const name of ['aiprovider:0123abcd', 'connector-legacy:conn_0001', 'plotter-token']) {
    const r = await api(`/api/me/secrets/${encodeURIComponent(name)}`, ben.token, { method: 'PUT', body: JSON.stringify({ value: 'synthetic-value-not-a-credential' }) })
    must(r.status === 200, `could not store ${name}: ${r.status}`)
  }
  for (const [vpName, viewport] of [['desktop', DESKTOP], ['narrow', NARROW]]) {
    const ctx = await browser.newContext({ viewport })
    const page = await ctx.newPage()
    rec.watch(page, `ben-${vpName}`)
    await signIn(page, url, 'ben')
    await page.getByTestId('nav-connectors').first().click()
    const panel = page.getByTestId('connectors-panel')
    await panel.waitFor()
    await page.getByTestId('secrets-section').waitFor()
    await page.waitForTimeout(800) // the dialog's entrance animation

    await rec.check('connectors', `${vpName}: provider-disabled is stated once, with no add form`, async () => {
      const note = page.getByTestId('providers-disabled-note')
      must(await note.count() === 1, 'no provider-disabled note')
      must(await page.getByTestId('provider-form').count() === 0, 'the add-provider form is shown while providers are disabled')
      await note.scrollIntoViewIfNeeded()
      await rec.shot(page, `connectors-providers-disabled-${vpName}`)
      const section = await page.getByTestId('ai-providers').innerText()
      const n = (section.match(/turned off/gi) || []).length
      must(n === 1, `"turned off" is said ${n} times in the provider section: ${JSON.stringify(section.slice(0, 400))}`)
      const boxes = await page.getByTestId('ai-providers').evaluate((s) => [...s.querySelectorAll('.rounded-lg.border')].length)
      must(boxes === 1, `${boxes} bordered boxes in the disabled provider section, expected the one statement`)
      const said = await note.innerText()
      must(/local inference/i.test(said) && /server configuration/i.test(said), 'the statement lost what stays local or where the switch lives')
      must(!/administrator (can|enables)/i.test(said), 'the statement still says an administrator can enable providers; the switch is server configuration')
      must(/supported methods/i.test(section) && /not an API key/i.test(section), 'the guidance on what counts as an API key is gone')
      return (await note.innerText()).replace(/\s+/g, ' ')
    }, page)

    await rec.check('connectors', `${vpName}: the connector intro says each thing once`, async () => {
      await panel.evaluate((el) => { el.scrollTop = 0 })
      await rec.shot(page, `connectors-intro-${vpName}`)
      const text = await panel.innerText()
      const upto = text.slice(0, text.indexOf('PERSONAL AI PROVIDERS') >= 0 ? text.indexOf('PERSONAL AI PROVIDERS') : text.search(/personal ai providers/i))
      const offered = (upto.match(/offered/gi) || []).length
      must(offered <= 1, `"offered" is explained ${offered} times before the provider section`)
      const signIn_ = (upto.match(/sign in|sign you in|live session/gi) || []).length
      must(signIn_ <= 2, `the no-sign-in / no-session caveat is repeated (${signIn_} mentions)`)
      must(/tokens and passwords are (not|never) stored in these fields/i.test(upto), 'the warning that secrets do not belong in connector fields is gone')
      must(/does not sign in|does not open a live session/i.test(upto), 'the warning that saving does not sign in is gone')
      return `${offered} "offered", ${signIn_} sign-in/session mention(s)`
    }, page)

    await rec.check('connectors', `${vpName}: stored secrets stay visible with providers off, and each says what it is`, async () => {
      const section = page.getByTestId('secrets-section')
      await section.scrollIntoViewIfNeeded()
      await page.waitForTimeout(200)
      await rec.shot(page, `connectors-stored-section-${vpName}`)
      const kind = async (name) => {
        const row = page.getByTestId(`secret-${name}`)
        must(await row.count() === 1, `${name} is not listed`)
        const k = row.getByTestId('secret-kind')
        must(await k.count() === 1, `${name} does not say what kind of secret it is`)
        return (await k.innerText()).trim()
      }
      const kinds = [await kind('aiprovider:0123abcd'), await kind('connector-legacy:conn_0001'), await kind('plotter-token')]
      must(/provider/i.test(kinds[0]) && /connector/i.test(kinds[1]) && /you/i.test(kinds[2]), `kinds are ${JSON.stringify(kinds)}`)
      const text = await section.innerText()
      must(/provider/i.test(text) && /connector/i.test(text), 'the section does not say it also holds provider keys and connector settings')
      must(!/Authenticated|Connected/.test(text) && !text.includes('synthetic-value-not-a-credential'), 'the section claims a connection or shows a value')
      must(await page.getByTestId('secret-form').count() === 0, 'the add-secret form is offered although nothing would use a new secret while providers are off')
      must(/can.t be added while external AI providers are turned off/i.test(await page.getByTestId('secrets-add-off').innerText()), 'the section does not say plainly why nothing can be added')
      const over = await panel.evaluate((el) => el.scrollWidth - el.clientWidth)
      must(over <= 1, `the dialog scrolls sideways by ${over}px`)
      return kinds.join(' | ')
    }, page)

    if (vpName === 'narrow') {
      await rec.check('connectors', 'removing one secret removes only that one, after confirmation', async () => {
        const remove = page.getByTestId('secret-remove-plotter-token')
        await remove.click()
        must((await remove.innerText()).trim() === 'Confirm remove', 'no confirmation step')
        must((await api('/api/me/secrets', ben.token)).body.secrets.length === 3, 'a secret was removed before confirmation')
        await remove.click()
        await page.getByTestId('secret-plotter-token').waitFor({ state: 'detached', timeout: 8000 })
        const left = (await api('/api/me/secrets', ben.token)).body.secrets.map((s) => s.name)
        must(left.length === 2 && left.includes('aiprovider:0123abcd') && left.includes('connector-legacy:conn_0001'), `the server now holds ${JSON.stringify(left)}`)
        return left.join(', ')
      }, page)
    }
    await ctx.close()
  }
} finally {
  await t.down()
}
t.finish()
