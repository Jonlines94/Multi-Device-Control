# Visual system (0.8.0)

Local only: no web fonts, CDNs, images or external scripts. Everything is in `app/static/css/app.css` and the
vanilla ES modules in `app/static/js`.

## Tokens
- Neutrals: five cool-graphite steps (`--rail`, `--bg`, `--surface`, `--surface-2`, `--field`), hairlines `--line`/`--line-2`.
- Lines Dev accent: `--cyan #28c8e8`, `--blue #4a7cf0`, `--magenta #d24cc6`. Used only for: selected nav, focus,
  selected/open device, progress, primary action, drawer/dialog edge, app start line.
- Status colour (green/amber/red) carries information only.
- Type: system fonts (Segoe UI Variable / Segoe UI / system-ui). Page 22px, section 12.5px, body 13px, meta 11.5px.
- Spacing: 4px scale (`--s1..--s6`). Radius 6px (controls) / 8px (dialogs); tables and rail have none.
- Signature: one thin cyan→blue→magenta line (`--sig`, `--sig-v`).

## Components
Rail + command bar (`shell.js`, `main.js`), tables (`table.grid`), buttons, segmented control, status dots,
right drawer (`drawer.js`), dialogs/toasts (`ui.js`), one line-icon family (`icons.js`, 24px grid, 1.5px stroke).

## Branding hierarchy
Lines Dev Ltd is the software manufacturer: its logo is permanent product branding and ships with the product in
`app/static/brand/`. The configurable **site logo** is the customer/installation (shown under "Installation" in the
rail, About and the page title). A site logo can never replace the Lines Dev identity.

- `lines-dev-logo-master.png`: the supplied artwork, untouched (1024x1024, transparent). Never edited.
- `lines-dev-logo.png` (480x333): the full lock-up, a straight crop of the master, shown at ~156px wide in the rail
  and ~300px on About. Aspect ratio is never altered (`height:auto`, intrinsic size set on the `<img>`).
- `lines-dev-mark.png` (192x120): the mark only, a straight crop, used by the collapsed (icon) rail.
- `icon-16/32/48/64/180/192/512.png`, `lines-dev.ico`: the mark centred on a dark rounded square (favicon, touch icon).
- `tools/make_brand_assets.py` (dev only, needs Pillow) regenerates every derivative from the master; it only
  crops and resamples, it never redraws.

## 0.8.0 components
Bulk selection bar (`bulk.js`), compact combinable filters (`fleet.js`), operation drawer (`operations.js`: progress,
per-device results, Retry failed, Stop), health check (`health.js`: Pass / Warning / Fail / N/A with expandable
technical details), quick actions (`quickactions.js`). One right-hand surface at a time: opening the operation
drawer closes the device drawer and vice versa.

## Sizing
Designed for 1920x1080 and 2560x1440 (the page is zoomed 1.15x from 2200px up). Checked at 1366x768 and at
125%/150% Windows scaling (1536x864 and 1280x720 effective). Below 1180px the rail collapses to icons.

## Sentence case
Older code writes labels in ALL CAPS. `tc()` in `ui.js` converts fully-upper-case strings to sentence case for
interface elements only (buttons, headings, table headers, labels, toasts). Device, group and note text is never altered.
