# PrintFlow 0.6.0: phone orders redesigned, auto customers, updates from inside the app

## What's new since 0.5.0
- **C1:** walk-ins with a name and phone, and accepted phone orders, become customers. The same phone (last 9 digits) and name reuses the existing customer, unchanged.
- **C2:** unpaid orders can be deleted by the Owner and cashiers, with a reason. The order is hidden everywhere and recorded in the audit log. Migration **0015**; the database refuses deleting paid orders.
- **C3/C4:** fixed sidebar (only the page scrolls) and more motion, off with reduced motion.
- **P4:** the portal follows the PC to a new address on the same Wi-Fi. Staff are warned when the printed QR code is out of date, and there is a router guide.
- **P5:** Word, Excel and PowerPoint files are counted and priced before the customer sends, at most 10 per request.
- **P6:** Download and Download PDF on order file cards.
- **P7:** Edit in Word, then Done editing, then Update price. The customer's tracking page shows the new price.
- **D1–D4:** the customer pages are redesigned:
  - first-page pictures of each file;
  - the shop's own colour;
  - Review and pay, with cash or MoMo chosen before sending;
  - Order sent, with confetti.
- **Network warning:** staff are warned when Windows treats the portal's Wi-Fi as Public.
- **Fixes:**
  - the reload keys no longer sign everyone out;
  - Choose your shop appears only when PrintFlow starts;
  - customer-page content no longer hides under the bars.
- **Updates (new):** Settings → Updates, and a banner for the Owner/Admin when a newer version is published. It uses Tauri's official updater (`tauri-plugin-updater` 2.14.1, `@tauri-apps/plugin-updater`). Updates must be signed with the publisher's key, and installing is always the owner's choice.

## Database
Migration **0015** (order deletion). The first start of 0.6.0 makes a checked backup, then migrates. It was rehearsed on a copy of a real database, with every row count unchanged.

## Internet
PrintFlow still works fully offline. Internet is used only to look for updates (once per run, when the owner is signed in) and to download one the owner chooses to install.

## Building and publishing
See `distribution/README.md`:
- the signing key, made once;
- the public repository `josephamuasi001/printflow-releases`;
- the download page on GitHub Pages;
- the steps for every release, including `distribution/make_release_files.py`.

## Upgrading a shop from 0.5.0
0.5.0 has no updater, so this one time:
1. Close PrintFlow and back up `%LOCALAPPDATA%\com.printflow.app`.
2. Download `PrintFlow-Setup.exe` from the download page and install it over 0.5.0.

From 0.6.0 on, updates come from Settings → Updates.

## Verification
Automated:
- backend suites for C1–C4, P4–P7, D1–D4 and the network warning;
- the migration rehearsal on a copy of a real database;
- Rust tests (53);
- the TypeScript check;
- browser checks:
  - staff screens;
  - the customer pages at phone size and at 780 px, with nothing hidden under the bars;
  - the real desktop app's shop switching, from 0.5.0.

Still to check after publishing:
- download and install from the download page on a second PC;
- with 0.6.0 installed, publish a test 0.6.1 and confirm Settings → Updates installs it and PrintFlow reopens;
- a real printer, using the printer test plan from the pitch notes.
