// Headless verification of the DARK theme + light logos (runs in WSL).
import { chromium } from 'playwright'

const URL = 'http://localhost:5174'
const out = {}
const browser = await chromium.launch()
const page = await browser.newPage({ viewport: { width: 1280, height: 880 } })
page.on('console', (m) => { if (m.type() === 'error') console.log('PAGE ERR:', m.text()) })

// relative luminance + contrast helpers injected into the page
const HELPERS = `
  function lum(c){const[r,g,b]=c.map(v=>{v/=255;return v<=0.03928?v/12.92:Math.pow((v+0.055)/1.055,2.4)});return 0.2126*r+0.7152*g+0.0722*b}
  function parse(s){const m=s.match(/rgba?\\(([^)]+)\\)/);if(!m)return[0,0,0];return m[1].split(',').slice(0,3).map(x=>parseFloat(x))}
  function contrast(fg,bg){const a=lum(parse(fg))+0.05,b=lum(parse(bg))+0.05;return +(Math.max(a,b)/Math.min(a,b)).toFixed(2)}
`

await page.goto(URL, { waitUntil: 'networkidle' })

// LOGIN screen first (wordmark on dark)
await page.waitForTimeout(400)
await page.screenshot({ path: '/tmp/dark-login.png' })
out.login = await page.evaluate(`(()=>{${HELPERS}
  const body=getComputedStyle(document.body).backgroundColor;
  const imgs=[...document.querySelectorAll('img[alt="ALIS"]')].map(i=>({src:i.currentSrc.split('/').pop(),natW:i.naturalWidth,shown:i.getBoundingClientRect().width>0}));
  return {bodyBg:body, logos:imgs};
})()`)

// log in
await page.fill('input[autocomplete="username"]', 'admin')
await page.fill('input[type="password"]', 'admin')
await page.click('button:has-text("Sign in")')
await page.waitForTimeout(1800)
await page.screenshot({ path: '/tmp/dark-landing.png' })

out.landing = await page.evaluate(`(()=>{${HELPERS}
  const body=getComputedStyle(document.body).backgroundColor;
  const aside=document.querySelector('aside');
  const sidebarBg=aside?getComputedStyle(aside).backgroundColor:null;
  const card=document.querySelector('[class*="card-sheen"]');
  const cardBg=card?getComputedStyle(card).backgroundColor:null;
  // greeting text
  const greet=[...document.querySelectorAll('p')].find(p=>/^Good /.test(p.textContent||''));
  const greetColor=greet?getComputedStyle(greet).color:null;
  // sidebar wordmark img + its contrast vs sidebar bg
  const logo=document.querySelector('aside img[alt="ALIS"]');
  const logoInfo=logo?{src:logo.currentSrc.split('/').pop(),natW:logo.naturalWidth,w:Math.round(logo.getBoundingClientRect().width)}:null;
  // a capability label + a muted label-caps for contrast
  const lab=document.querySelector('.label-caps');
  const labColor=lab?getComputedStyle(lab).color:null;
  return {
    bodyBg:body, sidebarBg, cardBg, greetColor,
    greetContrastVsBody: greet?contrast(greetColor, body):null,
    labelCapsColor: labColor, labelCapsContrastVsBody: lab?contrast(labColor, body):null,
    wordmark: logoInfo,
  };
})()`)

// open SEARCH (white watermark, dark panel)
await page.keyboard.press('Control+k')
await page.waitForSelector('[data-testid=search-panel]', { timeout: 5000 })
await page.waitForTimeout(700)
await page.screenshot({ path: '/tmp/dark-search.png' })
out.search = await page.evaluate(`(()=>{${HELPERS}
  const panel=document.querySelector('[data-testid=search-panel]');
  const wm=document.querySelector('[data-testid=search-watermark]');
  const wmImg=wm?wm.querySelector('img'):null;
  return {
    panelBg:getComputedStyle(panel).backgroundColor,
    watermarkOpacity: wm?getComputedStyle(wm).opacity:null,
    watermarkSrc: wmImg?wmImg.currentSrc.split('/').pop():null,
    watermarkShown: wmImg?wmImg.getBoundingClientRect().width>0:false,
    inputPlaceholderColor: (()=>{const i=panel.querySelector('input');return i?getComputedStyle(i,'::placeholder').color:null})(),
  };
})()`)
await page.keyboard.press('Escape')

// COLLAPSE sidebar → white monogram in the rail
const collapseBtn = page.locator('aside button[title="Collapse sidebar"]')
if (await collapseBtn.count()) { await collapseBtn.first().click(); await page.waitForTimeout(500) }
await page.screenshot({ path: '/tmp/dark-collapsed.png' })
out.collapsedRailMark = await page.evaluate(`(()=>{
  const m=document.querySelector('aside img[alt="ALIS"]');
  return m?{src:m.currentSrc.split('/').pop(), w:Math.round(m.getBoundingClientRect().width), natW:m.naturalWidth}:null;
})()`)

console.log(JSON.stringify(out, null, 2))
await browser.close()
