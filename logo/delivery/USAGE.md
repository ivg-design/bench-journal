# Bench Journal: using the logo

`overview.html` shows everything on this page in pictures.

## Which file

| Where | File |
|---|---|
| Title page, start screen, report cover | `logo/bench-journal-masthead-*` |
| Everyday use: README, documents, About window | `logo/bench-journal-horizontal-*` |
| Flat strips: header bar, website navigation | `logo/bench-journal-one-line-*` |
| Square spaces, or where the name already stands nearby | `logo/bench-journal-symbol-*` |
| The symbol below 24 px | `logo/bench-journal-symbol-small-*` |
| One color: stamp, engraving, label printer | `one-color/bench-journal-*-black.*`, `one-color/bench-journal-*-white.*` |
| App icon | `icons/app/tauri/` |
| Browser tab, home screen | `icons/web/` |
| State of the app: idle, live, recording | `icons/status/` |

The end of a file name says what the file is for:

- `amber-on-dark` and `amber-on-light` are the normal colors.
- `two-colors-on-dark` (yellow and blue) and `two-colors-on-light` (red and blue) are for the masthead, and for the symbol where the two lines stand for two channels.
- `black` and `white` are for a single color.

Take the SVG first, the PDF for print, and the PNG only where neither works.

## Space around it

The files have no margin of their own. Keep this much free on every side:

- Symbol, horizontal and one-line version: the width of the opening in the upper pulse. That is a third of the height of the symbol.
- Masthead: the height of the letter e.

## Letter spacing

- All letters stand one stroke width apart, measured from stroke to stroke. In the drawings that is 26 units in the masthead and 34 in the horizontal and the one-line version.
- In the masthead, every gap at the lines and at the dot of the j is half a stroke width.
- Beside the symbol, the feet of the n and the u reach half way across the gap. Between the two words in one line there are three stroke widths, up to the stem of the j.

The letters are drawn, not typed. Use the files as they are and don’t change the spacing.

## Smallest sizes on screen

| Version | Height | Width |
|---|---|---|
| Masthead | 40 px | 83 px |
| Horizontal | 24 px | 78 px |
| One line | 16 px | 140 px |
| Symbol | 17 px | 24 px |
| Small symbol | 16 px and its multiples | the same |

These sizes were checked as real pixels on a dark and a light background, without Retina doubling. One AI reader each read the masthead at 40 px and the horizontal version at 24 px correctly, but the second one found the details mushy. Both saw the logo before the letter spacing was evened out. Take these as lower limits. No people were asked. Print was not tested.

## Colors

| Name | HEX | RGB | Use | Contrast |
|---|---|---|---|---|
| Amber | `#E3A03A` | 227 160 58 | Lines on dark | 8.7 : 1 on `#0B0D10` |
| Dark amber | `#C65F00` | 198 95 0 | Lines on light | 4.2 : 1 on white, 3.7 : 1 on paper |
| Light gray | `#E2E6EC` | 226 230 236 | Name on dark | 15.5 : 1 on `#0B0D10` |
| Near black | `#15181C` | 21 24 28 | Name on light | 17.8 : 1 on white |
| Yellow | `#F0D04A` | 240 208 74 | Upper line on dark | 12.8 : 1 on `#0B0D10` |
| Light blue | `#5FB2F0` | 95 178 240 | Lower line on dark | 8.4 : 1 on `#0B0D10` |
| Red | `#B3261E` | 179 38 30 | Upper line on light | 5.7 : 1 on paper |
| Ink blue | `#1F3A8A` | 31 58 138 | Lower line on light | 9.1 : 1 on paper |
| Blue black | `#1B2234` | 27 34 52 | Name beside red and blue | 13.9 : 1 on paper |
| Cover | `#1B2329` | 27 35 41 | Ground of the small app icon | 7.1 : 1 against amber |

Paper is `#F4F0E3`. There are no print colors yet: CMYK or spot values have not been chosen or proofed.

## Lettering

The letters were drawn for this logo. They are not a typeface, so the name cannot be retyped.

## Please do not

- Put a version on the wrong background. On dark, the name of the `on-light` files disappears.
- Retype the name in another typeface.
- Stretch the logo.
- Shrink the full symbol below 24 px. Take the small symbol.
