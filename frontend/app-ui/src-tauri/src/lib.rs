//! ALIS — thin native desktop shell.
//!
//! The shell opens a native window that loads the front-end UI *served from the office
//! front-end PC* (the single source of truth — users' apps never go stale). The
//! UI talks to its own origin's `/api`, so the ONLY value this shell needs is the
//! connection TARGET (which front-end PC to load). That target is resolved at startup
//! from config — NEVER hardcoded — so it can be set at deploy and changed later
//! WITHOUT rebuilding the app.
//!
//! Target precedence (highest first):
//!   1. env var  ALIS_TARGET                (ops override / testing)
//!   2. config   alis-shell.conf.json       ("target_url" field; next to the exe, then CWD)
//!   3. default  http://127.0.0.1:5174         (local; set to the front-end PC LAN IP at deploy)
//!
//! NB: the precedence + default here are mirrored exactly by verify_target.py, which is the
//! runnable proof of this logic (the native binary itself builds on the Windows host).

use std::path::{Path, PathBuf};

use serde::Deserialize;
use tauri::{Manager, WebviewUrl, WebviewWindowBuilder};

/// Compiled-in fallback. Local loopback so it "just works" on the front-end PC itself
/// during dev; at deploy the conf file sets the front-end PC's LAN address — see alis-shell.conf.sample.json.
pub const DEFAULT_TARGET: &str = "http://127.0.0.1:5174";
pub const CONF_FILENAME: &str = "alis-shell.conf.json";

#[derive(Debug, Deserialize, Default)]
struct ShellConf {
    #[serde(default)]
    target_url: String,
    /// Optional fallback target — documented seam; not auto-used.
    #[serde(default)]
    target_url_tailscale: String,
}

/// Scheme + host[:port] of an office origin. Empty when the URL is not http(s).
pub fn origin_prefix(url: &str) -> String {
    let trimmed = url.trim();
    let (scheme, rest) = if let Some(r) = trimmed.strip_prefix("https://") {
        ("https://", r)
    } else if let Some(r) = trimmed.strip_prefix("http://") {
        ("http://", r)
    } else {
        return String::new();
    };
    let hostport = rest.split(['/', '?', '#']).next().unwrap_or("");
    if hostport.is_empty() {
        return String::new();
    }
    format!("{scheme}{hostport}")
}

/// In-window navigation may stay on the configured office origin, about:blank, or blob: downloads.
/// javascript:, file:, data:, and other http(s) hosts are refused.
pub fn navigation_allowed(target: &str, href: &str) -> bool {
    let href = href.trim();
    if href == "about:blank" || href.starts_with("blob:") {
        return true;
    }
    let origin = origin_prefix(target);
    if origin.is_empty() {
        return false;
    }
    href == origin || href.starts_with(&(origin.clone() + "/")) || href.starts_with(&(origin.clone() + "?"))
}

/// Office origin the shell may load. http(s) only, host required, no credentials or fragment.
/// javascript:, data:, file:, and credentialed URLs fall through so they never become the window.
pub fn is_allowed_office_origin(url: &str) -> bool {
    let trimmed = url.trim();
    let rest = if let Some(r) = trimmed.strip_prefix("https://") {
        r
    } else if let Some(r) = trimmed.strip_prefix("http://") {
        r
    } else {
        return false;
    };
    if rest.is_empty() || rest.contains('@') || rest.contains('#') || rest.contains(' ') {
        return false;
    }
    let hostport = rest.split('/').next().unwrap_or("");
    !hostport.is_empty()
}

/// Resolve (target_url, source) from an explicit env value + a conf file path. Pure so it
/// is unit-testable and mirrored by verify_target.py. A blank or disallowed value at any
/// tier falls through rather than loading a public website or a non-http origin.
pub fn resolve_target(env_val: Option<&str>, conf_path: Option<&Path>) -> (String, String) {
    if let Some(v) = env_val {
        let v = v.trim();
        if !v.is_empty() && is_allowed_office_origin(v) {
            return (v.to_string(), "env:ALIS_TARGET".to_string());
        }
    }
    if let Some(p) = conf_path {
        if p.exists() {
            if let Ok(text) = std::fs::read_to_string(p) {
                if let Ok(conf) = serde_json::from_str::<ShellConf>(&text) {
                    let t = conf.target_url.trim();
                    if !t.is_empty() && is_allowed_office_origin(t) {
                        return (t.to_string(), format!("conf:{}", p.display()));
                    }
                }
            }
        }
    }
    (DEFAULT_TARGET.to_string(), "default".to_string())
}

/// Find the conf file next to the executable, then in the current dir.
fn locate_conf() -> Option<PathBuf> {
    if let Ok(exe) = std::env::current_exe() {
        if let Some(dir) = exe.parent() {
            let p = dir.join(CONF_FILENAME);
            if p.exists() {
                return Some(p);
            }
        }
    }
    let cwd = PathBuf::from(CONF_FILENAME);
    if cwd.exists() {
        return Some(cwd);
    }
    // Return the exe-dir candidate (may not exist) so resolve_target reports it.
    std::env::current_exe()
        .ok()
        .and_then(|e| e.parent().map(|d| d.join(CONF_FILENAME)))
}

#[cfg_attr(mobile, tauri::mobile_entry_point)]
pub fn run() {
    let env_target = std::env::var("ALIS_TARGET").ok();
    let conf = locate_conf();
    let (target, source) = resolve_target(env_target.as_deref(), conf.as_deref());
    println!("[ALIS shell] connection target = {target}  (source: {source})");

    tauri::Builder::default()
        .setup(move |app| {
            // External http(s) target → load the served UI; anything else → a local asset
            // (the splash/fallback in ./shell).
            let url = if target.starts_with("http://") || target.starts_with("https://") {
                WebviewUrl::External(target.parse().expect("invalid ALIS target url"))
            } else {
                WebviewUrl::App(target.clone().into())
            };

            let allowed = target.clone();
            WebviewWindowBuilder::new(app, "main", url)
                .title("ALIS")
                .inner_size(1320.0, 880.0)
                .min_inner_size(960.0, 640.0)
                .resizable(true)
                .on_navigation(move |url| navigation_allowed(&allowed, url.as_str()))
                .build()?;

            // Window menu is left to the OS default frame; no custom menu clutter.
            let _ = app.get_webview_window("main");
            Ok(())
        })
        .run(tauri::generate_context!())
        .expect("error while running the ALIS shell");
}
