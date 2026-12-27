// Bench Journal desktop shell.
// The Python server (LaunchAgent com.ivgdesign.bench-journal) stays the backend. This shell shows a waiting
// screen, kicks the LaunchAgent if the server does not answer, then loads http://127.0.0.1:8787 directly
// (so the server's Host/Origin checks still pass). Pop-out windows load the same server with ?solo=<panel>.
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

use std::io::{Read, Write};
use std::net::TcpStream;
use std::process::Command;
use std::thread;
use std::time::{Duration, Instant};
use tauri::{Manager, WebviewUrl, WebviewWindowBuilder};

const SERVER: &str = "http://127.0.0.1:8787";
const AGENT: &str = "com.ivgdesign.bench-journal";

/// GET /api/state over a plain socket: true when the server answers 200.
fn server_up() -> bool {
    let Ok(mut s) = TcpStream::connect_timeout(&"127.0.0.1:8787".parse().unwrap(), Duration::from_millis(600)) else {
        return false;
    };
    let _ = s.set_read_timeout(Some(Duration::from_millis(1500)));
    if s.write_all(b"GET /api/state HTTP/1.1\r\nHost: 127.0.0.1:8787\r\nConnection: close\r\n\r\n").is_err() {
        return false;
    }
    let mut buf = [0u8; 13];
    s.read_exact(&mut buf).is_ok() && &buf == b"HTTP/1.1 200 "
}

fn kick_agent() -> String {
    let uid = Command::new("/usr/bin/id").arg("-u").output().map(|o| String::from_utf8_lossy(&o.stdout).trim().to_string()).unwrap_or_default();
    match Command::new("/bin/launchctl").args(["kickstart", &format!("gui/{uid}/{AGENT}")]).output() {
        Ok(o) if o.status.success() => format!("asked launchd to start {AGENT}"),
        Ok(o) => format!("launchctl kickstart failed: {}", String::from_utf8_lossy(&o.stderr).trim()),
        Err(e) => format!("launchctl: {e}"),
    }
}

fn set_status(w: &tauri::WebviewWindow, text: &str) {
    let _ = w.eval(&format!("window.setStatus && window.setStatus({})", serde_json::to_string(text).unwrap()));
}

/// Open (or focus) an instrument in its own window: panel = dps | o2 | cam.
#[tauri::command]
fn popout(app: tauri::AppHandle, panel: String) -> Result<(), String> {
    if !["dps", "o2", "cam"].contains(&panel.as_str()) {
        return Err("panel must be dps, o2 or cam".into());
    }
    let label = format!("solo-{panel}");
    if let Some(w) = app.get_webview_window(&label) {
        let _ = w.unminimize();
        let _ = w.show();
        return w.set_focus().map_err(|e| e.to_string());
    }
    let title = match panel.as_str() { "dps" => "DPS-150 — Bench Journal", "o2" => "2C23T — Bench Journal", _ => "Microscope — Bench Journal" };
    let url = format!("{SERVER}/?shell=tauri&solo={panel}");
    WebviewWindowBuilder::new(&app, &label, WebviewUrl::External(url.parse().unwrap()))
        .title(title)
        // Keep capture and server requests responsive when another window covers this one (macOS 14+).
        .background_throttling(tauri::utils::config::BackgroundThrottlingPolicy::Disabled)
        .inner_size(1100.0, 760.0)
        .min_inner_size(640.0, 480.0)
        .background_color(tauri::window::Color(13, 15, 18, 255))
        .build()
        .map(|_| ())
        .map_err(|e| e.to_string())
}

/// Close a pop-out window (the main window's "Bring it back").
#[tauri::command]
fn close_popout(app: tauri::AppHandle, panel: String) -> Result<(), String> {
    match app.get_webview_window(&format!("solo-{panel}")) {
        Some(w) => w.close().map_err(|e| e.to_string()),
        None => Ok(()),
    }
}

fn app_home() -> Result<std::path::PathBuf, String> {
    let home = std::env::var_os("HOME").ok_or("missing home folder")?;
    std::path::PathBuf::from(home).canonicalize().map_err(|e| e.to_string())
}

/// Snapshot of this window's web view as PNG (WKWebView takeSnapshot: no Screen Recording permission needed).
/// Only .png paths under the home folder.
#[tauri::command]
async fn snapshot(window: tauri::WebviewWindow, path: String) -> Result<serde_json::Value, String> {
    let home = app_home()?;
    let p = std::path::Path::new(&path);
    let parent = p.parent().and_then(|dir| dir.canonicalize().ok())
        .filter(|dir| dir.starts_with(&home));
    if !path.ends_with(".png") || !p.is_absolute() || parent.is_none() || p.is_symlink() {
        return Err("snapshot path must be an absolute .png path under the home folder".into());
    }
    let out = parent.unwrap().join(p.file_name().ok_or("missing filename")?);
    #[cfg(target_os = "macos")]
    {
        use std::sync::mpsc;
        let (tx, rx) = mpsc::channel::<Result<(usize, usize), String>>();
        window
            .with_webview(move |wv| unsafe {
                let wk: &objc2_web_kit::WKWebView = &*(wv.inner() as *const objc2_web_kit::WKWebView);
                let block = block2::RcBlock::new(move |img: *mut objc2_app_kit::NSImage, _err: *mut objc2_foundation::NSError| {
                    let res = (|| -> Result<(usize, usize), String> {
                        if img.is_null() {
                            return Err("WKWebView returned no image".into());
                        }
                        let img = &*img;
                        let tiff = img.TIFFRepresentation().ok_or("no TIFF representation")?;
                        let rep = objc2_app_kit::NSBitmapImageRep::imageRepWithData(&tiff).ok_or("no bitmap rep")?;
                        let props = objc2_foundation::NSDictionary::new();
                        let png = rep
                            .representationUsingType_properties(objc2_app_kit::NSBitmapImageFileType::PNG, &props)
                            .ok_or("PNG encoding failed")?;
                        // Replace the destination atomically without following a link or truncating an old PNG.
                        let tmp = out.with_extension(format!("png.{}.tmp", std::process::id()));
                        let mut file = std::fs::File::create_new(&tmp).map_err(|e| e.to_string())?;
                        if let Err(e) = file.write_all(&png.to_vec()).and_then(|_| std::fs::rename(&tmp, &out)) {
                            let _ = std::fs::remove_file(&tmp);
                            return Err(e.to_string());
                        }
                        Ok((rep.pixelsWide() as usize, rep.pixelsHigh() as usize))
                    })();
                    let _ = tx.send(res);
                });
                wk.takeSnapshotWithConfiguration_completionHandler(None, &block);
            })
            .map_err(|e| e.to_string())?;
        let (w, h) = rx.recv_timeout(Duration::from_secs(10)).map_err(|_| "snapshot timed out".to_string())??;
        return Ok(serde_json::json!({"path": path, "width": w, "height": h, "window": window.label()}));
    }
    #[allow(unreachable_code)]
    Err("snapshots are implemented for macOS only".into())
}

fn main() {
    tauri::Builder::default()
        .invoke_handler(tauri::generate_handler![popout, close_popout, snapshot])
        // WebKit can return to the bundled waiting page after the first
        // navigation. Recheck the server on each visit to that page only.
        .on_page_load(|view, page| {
            if view.label() != "main" || !matches!(page.event(), tauri::webview::PageLoadEvent::Finished) {
                return;
            }
            let splash = page.url().clone();
            if !matches!(splash.scheme(), "tauri" | "http" | "https")
                || !(splash.scheme() == "tauri" || splash.host_str() == Some("tauri.localhost"))
            {
                return;
            }
            let Some(main) = view.app_handle().get_webview_window("main") else { return };
            thread::spawn(move || {
                let t0 = Instant::now();
                let mut kicked = false;
                while main.url().ok().as_ref() == Some(&splash) {
                    if server_up() {
                        // BJ_EXTRA_QUERY (tests only), e.g. "&autocam=1"
                        let extra = std::env::var("BJ_EXTRA_QUERY").unwrap_or_default();
                        let mut url: tauri::Url = format!("{SERVER}/?shell=tauri").parse().unwrap();
                        if let Some(query) = extra.strip_prefix('&') {
                            url.set_query(Some(&format!("shell=tauri&{query}")));
                        }
                        // Leave the splash out of the Back history. A successful
                        // eval only queues navigation, so retry if it never leaves.
                        let script = format!(
                            "if (window.setStatus) location.replace({})",
                            serde_json::to_string(url.as_str()).unwrap()
                        );
                        match main.eval(&script) {
                            Ok(()) => {}
                            Err(e) => set_status(&main, &format!("Could not open the server: {e}")),
                        }
                        thread::sleep(Duration::from_secs(1));
                        continue;
                    }
                    let waited = t0.elapsed().as_secs();
                    if !kicked {
                        kicked = true;
                        let msg = kick_agent();
                        set_status(&main, &format!("The server on 127.0.0.1:8787 is not answering.\n{msg}…"));
                    } else {
                        set_status(&main, &format!("Waiting for the server… {waited} s\nLog: ~/Library/Logs/bench-journal.log\nRun scripts/install.sh from the Bench Journal folder."));
                    }
                    thread::sleep(Duration::from_millis(1000));
                }
            });
        })
        .run(tauri::generate_context!())
        .expect("error while running Bench Journal");
}
