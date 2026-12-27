"""Sync the approved Two Pulses delivery. Only maintainers refreshing the art need logo/delivery and npm ci."""
from pathlib import Path
import shutil
import subprocess

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "logo/delivery"
DESKTOP = ROOT / "desktop"
APP = SOURCE / "icons/app"
TAURI = DESKTOP / "src-tauri/icons"
WEB = ROOT / "static"


def main():
    if not (APP / "tauri/icon.icns").is_file():
        raise SystemExit("Expected the approved logo/delivery package")
    # Generate the auxiliary Tauri tiles first. Preserve the hand-tuned Mac sizes byte for byte.
    subprocess.run([DESKTOP / "node_modules/.bin/tauri", "icon", APP / "bench-journal-app-icon-square-1024.png",
                    "--output", TAURI], cwd=DESKTOP, check=True)
    for src in (APP / "tauri").iterdir():
        if not src.name.startswith(".") and src.is_file():
            shutil.copyfile(src, TAURI / src.name)
    for dest in ("icon/icon-1024.png", "dist/icon.png"):
        shutil.copyfile(APP / "bench-journal-app-icon-1024.png", DESKTOP / dest)
    for name in ("icon.svg", "favicon.ico", "apple-touch-icon.png", "icon-512.png"):
        shutil.copyfile(SOURCE / "icons/web" / name, WEB / ("icon.png" if name == "icon-512.png" else name))
    for form, dest in (("one-line", "wordmark"), ("masthead", "masthead"), ("symbol", "symbol")):
        shutil.copyfile(SOURCE / f"logo/bench-journal-{form}-amber-on-dark.svg", WEB / f"{dest}.svg")
    shutil.copyfile(WEB / "masthead.svg", DESKTOP / "dist/masthead.svg")
    for theme in ("light", "dark"):
        shutil.copyfile(SOURCE / f"logo/bench-journal-horizontal-amber-on-{theme}.svg",
                        ROOT / f"docs/images/logo-on-{theme}.svg")


if __name__ == "__main__":
    main()
