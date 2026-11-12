// Render test for the collapsible setup panel: bundle the ACTUAL ChecklistEntry / PlanReviewEntry (and SetupDisclosure /
// useSetupCollapse) from CapabilityHome.tsx with esbuild, stub only the state/api/leaf-UI modules, and
// renderToString at the two states that matter: a workflow beginning (no messages) vs a conversation with
// turns. Asserts the collapse default, ARIA, the compact summary, and that collapsing keeps the panel
// mounted (state preserved). No network, no backend.
import { build } from 'esbuild'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { mkdtempSync, rmSync } from 'node:fs'
import os from 'node:os'
import path from 'node:path'

const UI = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')

const STUBS = {
  chat: `import {createElement} from 'react'
    export const __state = { messages: [], uploads: [], currentId: 'c1', checklistId: 'cl-1',
      send: async()=>{}, startUpload: async()=>{}, busy:false, setChecklistId:(id)=>{__state.checklistId=id},
      setDraft:()=>{}, focusComposer:()=>{}, draft:'' }
    export function useChat(){ return __state }`,
  auth: `export function useAuth(){ return { user: { username: 'owner' } } }`,
  api: `export const api = { checklists: async()=>({checklists:[],errors:[]}), upload: async()=>({path:'x'}) }`,
  leaf: `import {createElement} from 'react'
    export function Landing(){return createElement('div',{'data-testid':'landing'})}
    export function ArchBackground(){return null}
    export function CapabilityIcon(){return null}`,
}

const stubPlugin = {
  name: 'stub',
  setup(b) {
    // Canonicalize each stubbed specifier to ONE path, so the entry and the component resolve to the SAME
    // stub module instance (sharing __state). (Previously ../state/chat and the absolute path became two.)
    const map = [
      [/state\/chat$/, 'chat', STUBS.chat], [/state\/auth$/, 'auth', STUBS.auth], [/api\/client$/, 'api', STUBS.api],
      [/components\/Landing$/, 'leaf', STUBS.leaf], [/components\/ArchBackground$/, 'leaf', STUBS.leaf],
      [/components\/icons$/, 'leaf', STUBS.leaf],
    ]
    for (const [filter, id] of map) {
      b.onResolve({ filter }, () => ({ path: id, namespace: 'stub' }))
    }
    b.onLoad({ filter: /.*/, namespace: 'stub' }, (a) => {
      const hit = map.find(([, id]) => id === a.path)
      return { contents: hit[2], loader: 'jsx', resolveDir: UI + '/src/components' }
    })
  },
}

const entry = `
import {createElement as h} from 'react'
import {renderToString} from 'react-dom/server'
import {ChecklistEntry, PlanReviewEntry} from '${UI}/src/components/CapabilityHome.tsx'
import {__state} from '${UI}/src/state/chat'
globalThis.__render = (Comp, messages) => { __state.messages = messages; return renderToString(h(Comp, {collapsible:true})) }
globalThis.__renderFull = (Comp, messages) => { __state.messages = messages; return renderToString(h(Comp, {})) }
globalThis.__C = {ChecklistEntry, PlanReviewEntry}
`

const TMP = mkdtempSync(path.join(os.tmpdir(), 'alis-setup-collapse-'))
const out = path.join(TMP, 'bundle.cjs')
await build({
  stdin: { contents: entry, resolveDir: UI, loader: 'js' },
  bundle: true, format: 'cjs', platform: 'node', jsx: 'automatic',
  outfile: out, plugins: [stubPlugin], logLevel: 'error',
  loader: { '.svg': 'empty', '.png': 'empty', '.jpg': 'empty', '.css': 'empty', '.woff': 'empty', '.woff2': 'empty' },
  define: { 'import.meta.env': '{"VITE_BRAND_NAME":"ALIS","MODE":"test","DEV":false,"PROD":true}' },
})
try { await import(pathToFileURL(out).href) } finally { rmSync(TMP, { recursive: true, force: true }) }

const R = []
const ck = (label, ok, detail='') => { R.push(ok); console.log(`  [${ok?'PASS':'FAIL'}] ${label}${ok?'':'  — '+detail}`) }
const { ChecklistEntry, PlanReviewEntry } = globalThis.__C
const MSG = [{ id: 'm1', role: 'assistant', text: 'prior answer' }]

// ---- beginning of a workflow (no messages): full setup is OPEN ----
const cOpen = globalThis.__render(ChecklistEntry, [])
ck('checklist (no messages) renders expanded (aria-expanded=true)', /aria-expanded="true"/.test(cOpen), 'no expanded attr')
ck('checklist (no messages) shows the full panel (Run checklist)', /Run checklist/.test(cOpen))

// ---- after the conversation has turns: collapses to a compact summary ----
const cCollapsed = globalThis.__render(ChecklistEntry, MSG)
ck('checklist (with turns) collapses (aria-expanded=false)', /aria-expanded="false"/.test(cCollapsed))
ck('collapsed header shows the compact summary', /using this conversation|No checklist chosen|no documents yet/.test(cCollapsed), cCollapsed.slice(0,120))
ck('collapsed panel region carries hidden (newest answer stays readable)', /hidden=""|hidden>/.test(cCollapsed))
ck('an obvious reopen control is present ("Set up")', /Set up/.test(cCollapsed))
ck('toggle is a real button with aria-controls (keyboard-operable)', /aria-controls="[^"]+"/.test(cCollapsed) && /<button[^>]*aria-expanded/.test(cCollapsed))
// state preserved: the panel (and the selected checklist) is still MOUNTED inside the collapsed region
ck('collapsing keeps the panel mounted — state preserved (checklist-entry present)', /data-testid="checklist-entry"/.test(cCollapsed))

// ---- Plan Review: same behavior ----
const pOpen = globalThis.__render(PlanReviewEntry, [])
const pCollapsed = globalThis.__render(PlanReviewEntry, MSG)
ck('plan review (no messages) expanded', /aria-expanded="true"/.test(pOpen) && /Review the plan/.test(pOpen))
ck('plan review (with turns) collapsed with summary + reopen control', /aria-expanded="false"/.test(pCollapsed) && /Set up/.test(pCollapsed))
ck('plan review collapsed keeps the panel mounted (plan-review-entry present)', /data-testid="plan-review-entry"/.test(pCollapsed))

// ---- negative control: the NON-collapsible (CapabilityHome) instance is unchanged / always full ----
const cFull = globalThis.__renderFull(ChecklistEntry, [])
ck('non-collapsible instance has NO disclosure toggle (CapabilityHome unchanged)', !/aria-expanded/.test(cFull) && /Run checklist/.test(cFull))

const nf = R.filter(x=>!x).length
console.log(`\n${nf?'FAIL':'PASS'}: setup-collapse — ${R.length-nf}/${R.length} passed, ${nf} failed`)
process.exit(nf?1:0)
