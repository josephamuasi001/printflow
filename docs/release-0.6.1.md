# PrintFlow 0.6.1: some pages in colour

## What's new since 0.6.0
Customers can ask for only some pages of a file in colour, for example "1, 3, 7-9". The other pages print in black and white.

- **K1, pricing:**
  - the colour pages are charged at the colour rate and the rest at the black-and-white rate, times the copies;
  - prices are calculated in the backend, in whole pesewas;
  - the page list is checked against the real page count: no page that does not exist, not empty, and not every page (that is just Colour);
  - the list is saved in one fixed form (`1,3,7-9`) in the line's price snapshot;
  - changing it is recorded in the order history (pages only, never amounts).
- **K2, customer page:**
  - a third colour choice, **Some pages in colour**, with a box for the pages and a live price;
  - wrong pages are explained next to the file and kept for the customer to fix;
  - Word, Excel and PowerPoint files are checked again once the shop PC has counted their pages.
- **K3, staff screens:**
  - the same choice on walk-in and phone order lines;
  - orders show "Colour pages: 3, 7–9 (4 pages) · Black and white: 16 pages".
- **K4, printing:**
  - a mixed file is printed as two separate jobs, each started by staff: the colour pages in colour, then the black-and-white pages;
  - double-sided, the whole sheet holding a colour page goes to the colour job, with its black-and-white side drawn in greys, so the two stacks fit back together sheet by sheet;
  - each job is recorded with its pages;
  - the file counts as printed only when both jobs are printed;
  - if the file's pages no longer match its order line, its colour pages are not printed until the line is corrected.

## Database
No migration: the colour pages live in the line's existing price snapshot (head stays **0015**). Snapshots saved before 0.6.1 are read and written back unchanged.

## Verification
Automated:
- `backend/tests/test_colour_pages.py` (40 tests: page lists, the engine, order lines, the customer page, Office files, the print jobs, printed counting);
- the existing pricing, order, portal, document and printing suites;
- Rust tests (54, with the new page-list check);
- the TypeScript check;
- a browser check: the customer page at phone size, then staff accepting the order and printing the two parts (the desktop app's printing is a stand-in there).

Still to check:
- a real printer: print a mixed file single-sided and double-sided, and check the stacks fit together;
- updating from 0.6.0 through Settings → Updates (the first real updater test).
