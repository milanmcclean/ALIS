# ALIS desktop shell — Windows hardware acceptance

This is a source-ready procedure, not a qualification. TypeScript and Rust checks
on a Mac do not prove WebView2, MSI, or Windows networking.

The employee access method remains the hosted office web app. Tauri is optional.

## What the source already enforces

- Target origin is http(s) only (`is_allowed_office_origin`).
- In-window navigation stays on that origin, `about:blank`, or `blob:` (`navigation_allowed`).
- CSP is `'self'` plus `blob:` for the admin console module.
- Login token stays in the web origin's storage; the shell does not add a second token store.
- File pickers, uploads, and downloads go through the hosted UI, not a native bypass.

## Hardware gate (Windows 10/11 with WebView2)

Run on a machine that is not Dell/Spark production.

1. Install WebView2 Runtime if the OS image does not already have it.
2. Place `alis-shell.conf.json` next to the built exe with `target_url` set to the
   office HTTPS origin once HTTPS is enabled (or a lab HTTPS origin; today's
   HTTP LAN origin is `http://FRONTEND-LAN-IP:5174`). Do not use `javascript:`, `file:`,
   or a credentialed URL. This procedure has not been run on Windows hardware.
3. Launch the exe. Confirm the window loads the hosted ALIS login, not a public site.
4. Sign in. Confirm session restore after closing and reopening the exe.
5. Upload a small PDF and a file above 256 MiB. Confirm progress, reload resume, and
   a successful processed card.
6. Download an annotated plan when one exists. Confirm a missing/expired artifact is
   not offered as a file.
7. Click an external citation-looking URL if present. Confirm the shell does not
   navigate away from the office origin.
8. Disconnect the LAN. Confirm the UI reports unavailability without marking jobs
   complete. Restore the LAN and confirm status polling resumes.
9. Sign in as a member and as the administrator in separate Windows sessions.
   Confirm the member never receives the admin console module.
10. Repeat behind Tailscale for administrator remote access. Do not expose a public
    administrator endpoint.
11. Build MSI (`npm run tauri:build` on that Windows host). Install, launch, then
    install an older build over it and confirm rollback of the shell binary only —
    the hosted UI remains the source of truth.
12. Record WebView2 version, Windows build, target origin, and pass/fail per step.

Do not mark Windows qualified until those steps are run on hardware.
