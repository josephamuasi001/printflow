# PrintFlow 0.4.0: any print shop, real printing, automatic Office files

0.4.0 turns PrintFlow from Faya Consult's app into one that any print shop
can install and set up for itself. It also prints the real document, every
page, and converts Word, Excel and PowerPoint files without staff help.

**No database change.** There is no new migration; the database stays at
**0014**. Everything new is stored as settings (`app_metadata` rows).

## What's new

### Any shop can set up PrintFlow (S1–S4)
- **Create your shop.** A new installation opens on three steps:
  1. the shop's name, phone, location and Mobile Money number;
  2. the shop's four-letter order code, with a live example such as
     `PF-2026-HOPP-000001`;
  3. the Owner/Admin account.

  An optional tick adds common services and paper names (A4, A3, A2,
  bond and art papers, scanning, typing, binding, lamination, banners),
  **never prices**. All of it is saved together, or nothing is.
- **Shop details** in Settings: name, phone, location, MoMo number and
  account name, and a message for the foot of receipts. Only the Owner/Admin
  changes them, and the audit log records which fields changed.
- **The shop's own name everywhere:** the sidebar, "Sign in to …", the
  payment receipt (name, location, phone and the shop's message), and the
  customer's upload and tracking pages. Customers no longer see "Faya
  Consult".
- **One set of MoMo details.** The Customer portal tab and Shop details now
  edit the same number and account name.
- **Get your shop ready** on the owner's dashboard. It shows five steps, all
  worked out from the shop's real data:
  - shop details;
  - published prices;
  - MoMo *(optional)*;
  - staff accounts *(optional)*;
  - the customer portal *(optional)*.

  The owner can hide the list and bring it back from Settings.

### Orders, printing and Office files (R1–R3)
- **One step at a time.** An order shows Accept → Files → Print → Cost →
  Payment, with only that step's buttons. Everything else is under **More
  details**. Accepting the MoMo or cash payment completes the order.
- **Real printing.** The print window shows what will print, lets staff
  choose the printer and checks that it can do the customer's settings.
  **Print** then sends every page of the verified PDF.
  - Black and white is made by PrintFlow itself, so it no longer depends on
    the printer driver.
  - **Use the Windows print dialog** remains as a backup. It is filled in
    with the customer's settings, and differences block printing.
  - The old print path printed the app screen (two blank pages). It is gone.
- **Office files convert themselves.** Word, Excel, PowerPoint and RTF files
  on open orders are converted to PDF with the Microsoft Office installed on
  the shop PC:
  - it works on a copy, with macros off and a time limit;
  - pages are counted;
  - a portal line is priced from the customer's choices when someone who may
    price has the order open.

  If a conversion fails, staff see the reason, **Try converting again**, and
  the manual Open in Word / Attach edited PDF box.

### Also since 0.3.0
- The dashboard, orders, payments, printing, reports, customers, employees,
  audit log and backups follow the Figma design (UI revamp U1–U4).
- Customer portal (P1–P3):
  - new app-style upload and tracking pages;
  - customers may send Office files, which the shop prices;
  - staff can prepare Office files by hand.

### Fixed: the installed customer portal
The installer built for 0.2.0 and 0.3.0 left out two folders:
- **the customer portal's pages:** phones got an error page, and the shop
  log shows `portal.html does not exist`;
- **the common-password list:** a brand-new installation could not check
  passwords, so first-run setup failed.

The backend build now includes both. A test (`test_packaging.py`) fails if a
new data folder is ever left out.

## Not changed
- **Taxes stay off** for every shop, as decided in Phase 6. Publishing a
  price list that holds a tax is refused.
- **Orders, payments, documents and history are untouched.** An existing
  shop keeps its order code: Faya's numbers stay `PF-2026-FAYA-…`.

## Requirements on the shop PC
- Windows 10 or 11, 64-bit.
- **Microsoft Office** (Word, Excel, PowerPoint) for automatic conversion.
  Without Office, conversion fails with the reason shown, and staff use the
  manual box as before.
- A real printer for colour and two-sided work. "Microsoft Print to PDF"
  saves a file and has no two-sided printing.

## Building the installer
1. `npm run build:backend`: builds `backend\dist\printflow-backend.exe`
   with the portal pages, the password list and the migrations inside.
2. `npm run tauri build`: builds
   `src-tauri\target\release\bundle\nsis\PrintFlow_0.4.0_x64-setup.exe`.

## Upgrading the shop PC from 0.3.0
1. Close PrintFlow. Copy `%LOCALAPPDATA%\com.printflow.app` to a USB drive.
2. Run `PrintFlow_0.4.0_x64-setup.exe` and install into the same folder.
3. Start PrintFlow and sign in as the Owner/Admin.
   - A bar says **Set up your shop** until the shop's name is saved in
     Settings → Shop details.
   - The MoMo number and name entered earlier in the Customer portal tab
     already show there. The first save moves them into Shop details.
4. Check the portal firewall rule
   ([portal-network-checklist.md](portal-network-checklist.md)), then open
   the customer page on a phone. It should show the shop's name.

## A new shop
Install, start PrintFlow and follow **Create your shop**. Keep the recovery
code somewhere safe. Then work through **Get your shop ready**, in
particular entering and publishing your prices.

## Verification
Automated:
- backend tests for each part (shop setup, shop details, the MoMo move, the
  customer pages, the getting-started steps, permissions and the 124-route
  count, Office conversion with real Word, pricing, payments, the portal);
- the Rust print tests;
- the TypeScript check and production build;
- browser checks on throwaway databases of the order steps, the print
  window, Create your shop, the shop name everywhere and the getting-started
  list.

The freshly built backend exe was started on a throwaway data folder and
set up as a new shop. It refused a common password, then created the shop
with its order code and starter catalogue.

Still to check on the shop PC:
- a phone order end to end on the installed app (upload page, tracking
  page, MoMo details);
- a colour, two-sided job on the real printer;
- one Word file converting automatically.
