fn main() {
    // App commands callable from the server's pages (remote URL): declared here, granted in capabilities/default.json.
    tauri_build::try_build(
        tauri_build::Attributes::new()
            .app_manifest(tauri_build::AppManifest::new().commands(&["popout", "close_popout", "snapshot"])),
    )
    .expect("failed to run tauri-build");
}
