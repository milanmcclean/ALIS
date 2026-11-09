# ALIS — native desktop shell (Tauri v2)

A **thin native window** that loads the ALIS front-end UI *served from the office front-end
PC*. It does NOT bundle the app — the front-end PC stays the single source of truth, so an
user's installed app never goes stale (update the PC, everyone's app updates). The shell's
only job: resolve the **connection target** and open a native window pointing at it.

## Why a native shell (vs. a browser tab)
- Own app icon + window + title ("ALIS"), no browser chrome — launches like installed
  software.
- Hardens the launch story: a user double-clicks the app instead of opening a browser at a
  dev-server URL.
- The UI, auth, the 5 capabilities, web-search (OFF by default), the admin console (admin-only),
  and multi-user isolation are **unchanged** — they run inside the native window exactly as in the
  browser (the shell wraps; it does not fork or modify the UI).

## Connection target (configurable — NO hardcoded URL, no rebuild to change)
Resolved at startup by `src/lib.rs::resolve_target`, precedence highest first:
1. **env** `ALIS_TARGET` (ops/testing override)
2. **conf** `alis-shell.conf.json` next to the app (`target_url`)
3. **default** `http://127.0.0.1:5174` (local; for dev on the front-end PC itself)

At deploy, set `alis-shell.conf.json` `target_url` to the front-end PC's **LAN address**
(users, in-office, zero setup). Changing it needs **no rebuild**. See `alis-shell.conf.sample.json`. The same logic is proven by
`verify_target.py`. Non-http(s) targets, credentials, and fragments are refused and fall through.

Because the UI calls its API with **relative `/api`**, loading it from the target origin makes the
app talk to that same host's BFF automatically — the target is the only value the shell needs.

## Build (on the Windows build host — NOT in WSL)
Tauri Windows apps build on Windows (MSVC + WebView2); they are not cross-compiled from Linux. On a Windows machine with the prereqs
([Rust](https://rustup.rs), Microsoft C++ Build Tools, WebView2 runtime):

```bash
cd app-ui
npm install                                   # pulls @tauri-apps/cli (devDep)
npm run tauri icon src-tauri/icons/icon-source.png   # generate the icon set (incl. .ico)
npm run tauri:build                           # → src-tauri/target/release/bundle/ (.msi / .exe)
```

`npm run tauri:dev` runs the shell against the dev server (`devUrl` http://localhost:5174) for
local iteration.

## Install on a user's machine (feeds the USB users' package)
1. Install the produced `ALIS_x.y.z_x64.msi` (or copy the portable `.exe`).
2. Drop `alis-shell.conf.json` next to the app with `target_url` = the front-end PC's LAN
   address (or set the `ALIS_TARGET` env var). No URL typing by the user.
3. Launch "ALIS" — it opens the native window on the served UI.

## Sealed posture
The shell grants only `core:default` capabilities (see `capabilities/default.json`) — no http/shell/
filesystem plugins. Its only outbound is the window loading the **configured front-end target**; it
adds no other egress. Rust deps are `tauri` (no extra features) + `serde`/`serde_json` (parsing only).

WebView CSP (`tauri.conf.json`) is no longer `null`. It is origin-locked to `'self'` (the window's
configured `target_url`) plus `data:`/`blob:` for images. `script-src` is `'self' blob:` so the
authenticated administrator bundle can be imported after a same-origin fetch; that blob is created
in-page from `/api/admin/ui/console.js` and is not a remote script host. It does not allow arbitrary
`http:`/`https:` hosts. The office front-end origin must be set in `alis-shell.conf.json` or
`ALIS_TARGET`. HTTP LAN origins still work as `'self'` of that loaded URL; mixed-origin fetches do
not. HTTPS termination in front of the BFF is an owner-controlled deployment prerequisite, not a
shell workaround. This is not a Windows hardware qualification: the shell has not yet been run
against the front-end host from a client workstation.
