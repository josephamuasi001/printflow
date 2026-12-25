# PrintFlow 0.8.0: the W-series (online ordering)

Customers outside the shop can send print orders over the internet, through a Cloudflare Tunnel that PrintFlow
runs and watches itself. The owner's decisions: free Test mode first (trycloudflare), the shop's own domain later
(Live mode), MoMo only for online orders, nothing printed before the order is fully paid, online orders never
cancelled automatically. The Wi-Fi portal is unchanged and still works without internet.

Owner guide and technical notes: [online-ordering.md](online-ordering.md).

## What's new since 0.7.0
- **W1, online portal:** a second listener on `127.0.0.1` (only cloudflared reaches it), open only while online
  ordering is on and only for the shop's online address. Its own limits: 3 new requests per customer per hour,
  20 waiting online orders, 90 MB per file. Orders get an **Online order** badge.
- **W2, the tunnel:** cloudflared 2026.12.2 is bundled (Apache-2.0, Cloudflare-signed, checksum-pinned), started,
  restarted after a failure and ended with PrintFlow. Test mode (temporary address) and Live mode (the owner pastes
  the tunnel token; it is encrypted for this Windows user on this PC, never shown again, never logged).
  New tab: Customer portal → **Online ordering** (link, QR code, status; settings for the Owner/Admin).
- **W3, pay before printing:** online customers pay by MoMo and type the transaction ID on the tracking page.
  Staff see the ID on the order, check it in the MoMo statement, and the payment form is prefilled. An online order
  can be printed only when fully paid (checked by the service and by the database).

## Database
- **0019** adds `orders.online`, `orders.momo_claim_id`, `orders.momo_claim_at` and `portal_submissions.online`
  with `ALTER TABLE` (no table is rebuilt). Triggers keep the online mark fixed and refuse to print an online order
  that is not fully paid.

Rehearsed on a read-only snapshot of a real shop database: 0018 → 0019, row counts and order rows unchanged,
older triggers identical, integrity and foreign keys OK, old orders not marked online. (PrintFlow was open, so the
snapshot held the main database file's saved content.)

## Verification
- Related backend suites: orders, printing, payments and dashboard 189 passed; online, portal, permissions,
  packaging and migrations 174 passed and 1 failed (an older test expecting the old payment reply; updated and
  re-run, passing). New suites: online portal (18), tunnel (7), online payment (3).
- TypeScript check and Tauri build check.
- A real Quick Tunnel from this PC against a throwaway database: page and files over HTTPS, a 45 MB upload,
  order sent and marked online, the customer's real address recorded, MoMo ID seen by staff, other hosts refused.

## Still to check
- Live mode with the shop's real domain and token.
- Phones on mobile data, and the staff screens of the Online ordering tab in the real app.
- The installer is about 56 MB bigger (cloudflared). Before building on another PC, run
  `.venv\Scripts\python.exe -I distribution\get_cloudflared.py`.
- On a real printer: landscape double-sided (short edge) and mixed-colour files.
