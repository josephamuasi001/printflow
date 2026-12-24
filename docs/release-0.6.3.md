# PrintFlow 0.6.3: new icon and employee pictures

## What's new since 0.6.2
- **I1, the icon:** a white printer on PrintFlow blue (#2563eb) in a rounded square, the same mark as at the top of the sidebar. The source is `public/printflow.svg` (also the window's tab icon); every size in `src-tauri/icons/` was made from a 1024 × 1024 drawing of it with `tauri icon`.
- **I2, employee pictures:**
  - only the Owner/Admin (`employees.manage`) adds, changes or removes a picture, for anyone including themselves: **Employees → Manage → Picture**;
  - everyone sees their own picture in the top bar, the sidebar and My account, and cannot change it; employees without a picture keep their initials;
  - PNG or JPEG, at most 5 MB; the pixel size is read from the file's header first (over 10,000 pixels a side is refused before anything is decoded);
  - PrintFlow draws a centred 256 × 256 square and saves that as a fresh PNG: the uploaded file is never stored, so hidden data (such as a photo's location) never reaches the database;
  - each change is in the audit log (`employee.picture_set`, `employee.picture_removed`: who, for whom, when), never the picture.

## Database
Migration **0016** adds one table, `employee_photos` (one row per employee with a picture; the database refuses anything over 300,000 bytes). No existing table is rebuilt and no trigger is touched. Pictures are in the database, so they travel with every backup.

Rehearsed on a read-only snapshot of a real shop database: startup made its pre-migration backup, migrated 0015 → 0016 and passed the trigger checks; integrity OK and every row count unchanged.

## Verification
Automated:
- `backend/tests/test_employee_photos.py` (14 tests: pictures always 256 × 256 PNG, hidden text dropped, non-pictures and huge pictures refused, only the Owner/Admin can set, show or remove, employees see only their own, the audit log, the database limit);
- employees, permissions (the route table includes the four new routes) and migration suites;
- the TypeScript check;
- a browser check: the admin adds a cashier's picture and their own (top bar and sidebar follow), a wrong file is explained, the cashier sees theirs on My account with no way to change it.

Still to check:
- the new icon on the taskbar and Start menu after installing 0.6.3 (Windows may show the old icon until it refreshes its icon cache);
- a phone photo taken sideways may appear turned (PrintFlow does not read the photo's rotation note); crop or rotate it before uploading.
