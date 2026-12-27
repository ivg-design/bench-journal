# Bench Journal: logo files

Finished on 2026-12-26 from the design "two pulses". Start with `overview.html`. `USAGE.md` says which file goes where.

| Folder | Contents |
|---|---|
| `logo/` | Masthead, horizontal, one line and symbol in color, as SVG and PDF. Small symbol as SVG |
| `one-color/` | The same in black and in white |
| `png/` | Transparent PNG of every version, 2000 px wide, the symbol 1024 px |
| `icons/app/` | App icon at 1024 px, with macOS shape and as a plain square, and the small version as SVG |
| `icons/app/tauri/` | The icon files under the names the app's build expects |
| `icons/web/` | Browser tab and home screen |
| `icons/status/` | Idle, live and recording, in black for tinting |
| `source/` | The symbol with editable strokes |

## App integration

The app uses the supplied icons and SVGs. To sync a new delivery, run `npm ci` in `desktop/`,
then `python3 desktop/icon/make_icon.py` and `scripts/install.sh --build` from the repository root.
See [Architecture](../../docs/ARCHITECTURE.md) for the packaging details.

## How the app icon behaves in macOS 26

Checked on macOS 26.6 with a test app, in the dark and in the light icon style:

- From 128 px the icon is the notebook. The system only adds its own fine edge.
- Up to 64 px it is the cover of the notebook, seen flat: amber lines on dark. The reverse, dark lines on amber, was tried and dropped, because the dark icon style recolors the amber and the lines vanish.
- At 16 and 32 px macOS put every version that was tried on a plate. The tile therefore fills the whole picture, which leaves only a thin rim.

## Left out on purpose

- Stacked version with the symbol above the name: the masthead fills that role.
- Horizontal and one-line version in two colors: the two colors belong to the lines, and there the name is the subject.
- Icon sizes for iOS, Android and the Windows Store: the app is built for the Mac.
- A layered icon for Apple's Icon Composer: the app's build uses the classic icon file.

## Still open

- Similar logos: this version was only compared by description, with 1,432 existing logos and two web searches. The nearest are Tailwind CSS (two stacked waves) and reapp (two offset brackets). A search by picture has not been made, and there was no legal check.
- The logo has been read by AI readers, not by people. They saw it before the letter spacing was evened out.
- Nothing has been printed or proofed.
