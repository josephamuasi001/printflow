# Online ordering (W-series)

Customers anywhere on the internet can send print orders to the shop, through a Cloudflare Tunnel that PrintFlow
runs itself. The Wi-Fi portal is unchanged and keeps working without internet.

## For the shop owner

**Where:** Customer portal → **Online ordering** (everyone sees the link and QR code; only the Owner/Admin changes it).

**Before you start:** phone ordering must be set up (prices and print options). Setting the shop's MoMo number and
name (Customer portal → Ordering and payments) lets online customers pay by MoMo; without it they pay cash at the
counter.

### Test mode (free, no domain)
1. Turn online ordering on, choose **Test**, save.
2. After a few seconds the status turns green and shows an address like `https://some-words.trycloudflare.com/`.
3. Copy the link or save the QR code and share it.

The test address **changes every time PrintFlow (or the tunnel) restarts**, so it is for trying things out, not
for printing on flyers.

### Live mode (the shop's own address)
1. Get a domain (for example `myshop.com`) and add it to a free Cloudflare account.
2. In Cloudflare: Zero Trust → Networks → Tunnels → **Create a tunnel** (Cloudflared).
3. Cloudflare shows an install command. **Do not run it.** Paste it into "Tunnel token" in PrintFlow.
4. Add a public hostname, e.g. `order.myshop.com`, service **HTTP**, URL `127.0.0.1:<port shown in PrintFlow>`.
5. In PrintFlow choose **Live**, type `order.myshop.com`, save. The status turns green when connected.

The token is encrypted for this Windows user on this PC. It is never shown again and never written to the logs.
To move to another PC, paste it again there (or make a new one in Cloudflare).

### How an online order goes
An online order works exactly like a Wi-Fi or phone order; only the **Online order** badge tells it apart.
1. The customer uploads files, chooses the settings and sees the price (same prices as the Wi-Fi portal), and
   chooses cash at the counter or MoMo.
2. The order appears with an **Online order** badge. Accept it and print it as usual: printing does not wait for
   the payment.
3. A customer paying by MoMo can type the **transaction ID** on their tracking page. The order shows that ID:
   **check it in the MoMo statement**, then record the payment (method and ID are filled in).
4. Accountability is the same as for every order: each print is recorded with its price (reprints as reprints),
   printed-but-unpaid orders show on the dashboard and in the staff report, and at the end of the day the money is
   handed over and checked by the Owner/Admin (Business → Money check).

Online orders are never cancelled automatically.

*Changed in 0.10.1 (owner's correction): before, an online order could only be printed once fully paid by MoMo,
and cash was not offered online.*

### Limits
- 3 new requests per customer per hour, at most 20 online orders waiting, 90 MB per file (Cloudflare's free
  plan refuses uploads over 100 MB). These are separate from the Wi-Fi portal's limits.
- The PC must be on, with PrintFlow open and internet working, for customers to reach the shop.

### If the status is not green
| Message | What to do |
|---|---|
| The tunnel program (cloudflared) is missing | Reinstall PrintFlow. |
| Paste the tunnel token from Cloudflare | Paste the token from Cloudflare (Live mode). |
| The saved tunnel token cannot be read on this PC | It was saved by another Windows user or PC: paste it again. |
| Cloudflare refused the tunnel token | Copy it again from Cloudflare and paste it. |
| Port … is already in use on this PC | Another shop on this PC is online, or another program uses that port. Under Settings, type another **Port on this PC** (for example 8382) and save. In Live mode, change the port in Cloudflare's public hostname too. |
| The tunnel stopped | No internet, or the PC was asleep, or Cloudflare is not reachable. PrintFlow keeps trying (every 5 s, up to every minute). |

## Technical notes
- A second listener on `127.0.0.1` (own port, default 8381, set under Settings → *Port on this PC*; never the
  Wi-Fi portal's port, and the Wi-Fi portal never takes it) serves only `/o/`, `/t/`, `/api/track…`,
  `/api/shop` and `/static/`. It is open only while online ordering is on and accepts only the configured hostname
  (Live) or the current trycloudflare hostname (Test). The customer address comes from `CF-Connecting-IP`, trusted
  only on this listener.
- cloudflared 2026.12.2 (Apache-2.0, Cloudflare-signed) ships next to the backend. It is fetched for builds by
  `distribution/get_cloudflared.py` (pinned SHA-256) into `backend/vendor/` (not in git). It runs with
  `--no-autoupdate`, without PrintFlow's environment variables, in a Windows job object so it ends with PrintFlow.
  Its output is read only for the test address and connection state, never logged.
- Migration 0019: `orders.online`, `orders.momo_claim_id/at`, `portal_submissions.online`; the online mark cannot
  change. Its two "paid before printing" triggers were dropped by migration 0022 (0.10.1).
- Staff API: `/api/v1/online/status`, `/qr.svg` (portal.qr); `/settings`, `/token`, `/restart` (settings.manage).

## Real-tunnel check (2026-12-25)
Run from this PC against a throwaway database, through a real Quick Tunnel:
- the tunnel connected and the address was picked up;
- the page, its CSS/JS, the tracking page and the shop info loaded over HTTPS with the strict page policy;
- a small PDF and a 45 MB PDF uploaded (the 45 MB one in about 24 s), the thumbnail loaded;
- an upload sent without a size (chunked) also arrived: Cloudflare passes it on with its size;
- the order was sent, marked online, the customer's real address recorded (not 127.0.0.1);
- the MoMo ID was cleaned (`MP241225.1234`) and seen by staff;
- a different Host header was refused (403 by Cloudflare); the Wi-Fi portal's keyed pages are not reachable online;
- stopping PrintFlow's tunnel stopped cloudflared.

Not checked: Live mode with a real domain and token (needs the shop's domain), and phones on mobile data.
