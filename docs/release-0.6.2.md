# PrintFlow 0.6.2: page orientation

## What's new since 0.6.1
Customers and staff choose how each file's pages sit on the sheet: **Automatic** (as the file is, the default), **Portrait** or **Landscape**. Orientation is free: it never changes the price.

- **O1, saving it:**
  - the orientation is saved with the line's print choices (the price snapshot), only when Portrait or Landscape is chosen;
  - it is allowed only for printing services; anything other than portrait or landscape is refused;
  - changing it is recorded in the order history;
  - Word, Excel and PowerPoint files priced at the counter carry it in the line's notes.
- **O2, screens:**
  - an orientation pill next to Sides on the customer page;
  - an Orientation choice on walk-in and phone order lines;
  - orders, the print queue and the Print window show Portrait or Landscape (Automatic is not shown).
- **O3, printing:**
  - Portrait or Landscape turns every page to match (Automatic keeps the old rule: a landscape page turns only to fill the sheet);
  - double-sided Landscape flips on the short edge, so the backs read the right way up;
  - the printer check refuses with the reason when the printer cannot print double-sided, or keeps another flip setting;
  - the orientation is saved on the print attempt and in the audit log.

## Database
No migration (head stays **0015**). Snapshots and print attempts saved before 0.6.2 read and write back unchanged.

## Verification
Automated:
- `backend/tests/test_orientation.py` (8 tests: order lines, history, refusals, the customer page, the print attempt);
- the related pricing, order, portal, document and printing suites;
- Rust tests (58, including page turning and short-edge double-sided);
- the TypeScript check.

Still to check:
- a real printer: print a landscape file double-sided and check the backs read the right way up.
