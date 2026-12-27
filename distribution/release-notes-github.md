## PrintFlow 0.10.0

**Download:** `PrintFlow-Setup.exe` below (Windows 10 or 11, 64-bit). Already using PrintFlow 0.6.0 or later? It updates itself from **Settings → Updates**.

### New: the admin money check (only the Owner/Admin confirms the money)
- **Money stays "awaiting admin check"** until the Owner/Admin has counted it. The order still shows as paid and the customer can still collect; it reads **Paid – awaiting admin check**, and each payment shows whether it is checked.
- **Staff hand over, they do not count.** On the Payments page the cashier presses **Hand over my money**. They see their Mobile Money and bank payments, but not how much cash the drawer should hold. After handing over they take no cash until the admin has checked; Mobile Money and bank transfers still work.
- **Business → Money check** (Owner/Admin only): each hand-over with the cash expected in the drawer (the float plus the cash taken). Count the cash, mark each Mobile Money and bank payment **Found** or **Not found** against the shop's statement, and accept. Any difference needs a note, is recorded against that person, and can never be changed. Your count closes their cash shift.
- **Someone left without handing over?** Their money shows under *Still with staff*; press **Hand over for them**, then check it.
- **Day accepted:** a day is accepted when every payment of it is checked. The day's view shows each person's money checked, awaiting the check, not handed over and not found, the hand-overs with what you found, and that day's unexplained outside prints for information.
- **Dashboard** line for money waiting for your check or still with staff; a **Money check** table and a check column for Mobile Money in the staff report; the **Reports** page shows how much of the revenue you have checked (also in the CSV).

### After updating
- Tell staff: at the end of their shift they press **Hand over my money** instead of counting and closing.
- Each day, open **Business → Money check**, count and accept.
- Payments from before this update count as already checked. A cash shift that is still open goes into that person's first hand-over.
- The Owner/Admin's own payments are checked when recorded, and the Owner/Admin still counts and closes their own shift.

### Installing
If your browser says the file is not commonly downloaded, choose **Keep**. If Windows shows "Windows protected your PC", choose **More info → Run anyway**.

SHA-256 of the installer: see the download page or `SHA256` below.
