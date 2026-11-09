# ALIS desktop shell — hardware acceptance (not yet run)

This is a **source-prepared** checklist. Completing it requires a Windows machine
with Rust, the Microsoft C++ Build Tools, WebView2, and a reachable office
front-end origin. macOS source review and `tauri.conf.json` inspection are **not**
Windows qualification.

Do not record a Windows pass from a Linux/macOS compile, a CI typecheck, or this
file existing.

## Evidence this file does not constitute

| Claim | Status |
| --- | --- |
| Source build of the Tauri crate on macOS/Linux | not a Windows run |
| WebView CSP present (`'self'` of the configured office origin; no arbitrary `http:`/`https:`) | source posture, not a Windows run |
| `core:default` only; no filesystem/shell/http plugins | source posture, not a Windows run |
| MSI/EXE produced on Windows | **not done here** |
| Login, session restore, uploads, downloads on Windows WebView2 | **not done here** |

## CSP and HTTPS

The shell loads whatever origin `resolve_target` returns (`ALIS_TARGET`,
`alis-shell.conf.json` `target_url`, or the local default) after refusing
non-http(s) schemes, credentials, and fragments. CSP is `'self'` of
that loaded origin. `script-src` also allows `blob:` only so the signed-in admin
console can `import()` a blob created from the same-origin authenticated fetch of
`/api/admin/ui/console.js`. An HTTP LAN `target_url` remains `'self'` for that
page; the shell no longer allows fetches to arbitrary http/https hosts. Putting
TLS in front of the BFF is an owner-controlled deployment step. Until that exists,
office clients must use the configured LAN origin, not a public website.

## Hardware acceptance test (Windows build host)

Prerequisites: Rust, MSVC C++ Build Tools, WebView2 runtime, network to the
front-end PC.

1. `cd frontend/app-ui && npm install`
2. `npm run tauri icon src-tauri/icons/icon-source.png`
3. `npm run tauri:build`
4. Install the produced `ALIS_*.msi` (or run the portable `.exe`) on a
   **second** Windows workstation, not only the build host.
5. Place `alis-shell.conf.json` next to the app with `target_url` set to the
   office front-end origin. Confirm a wrong origin does not silently fall back
   to a public website.
6. Launch ALIS. Sign in as an ordinary member. Confirm session restore after
   quit/reopen. Confirm logout returns to the login screen.
7. Confirm the window cannot reach an origin other than the configured target
   (paste a different URL; deep links, if any, must be rejected or unused).
8. Attach a supported PDF, send it, and download an annotated plan **when the
   backend actually produced one**. If none exists, the UI must say unavailable.
9. Repeat sign-in as a second user. Confirm the first user's conversations and
   uploads are absent.
10. Confirm a member cannot open the administrator bundle by rewriting the
    loaded path.
11. Record WebView2 version, Windows build, ALIS MSI version, `target_url`
    scheme (http vs https), and pass/fail per step.

Until those records exist, ALIS is **not** Windows-qualified.
