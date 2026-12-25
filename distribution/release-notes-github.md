## PrintFlow 0.8.0

**Download:** `PrintFlow-Setup.exe` below (Windows 10 or 11, 64-bit). Already using PrintFlow 0.6.0 or later? It updates itself from **Settings → Updates**.

### New: online ordering
- **Orders from anywhere:** customers open the shop's link or QR code, upload files, choose the settings and see the price. The Wi-Fi portal is unchanged and still works without internet.
- **Test mode:** a free temporary address (it changes whenever PrintFlow restarts), for trying it out.
- **Live mode:** the shop's own address, for example `order.myshop.com`, through a free Cloudflare account. The tunnel token is encrypted on this PC and never shown again.
- **MoMo before printing:** online customers pay by Mobile Money and type the transaction ID on their tracking page. Staff check it in the MoMo statement; the payment form is filled in. An online order can only be printed once it is fully paid.
- **Online order badge** on the order lists and dashboard.
- **Limits online:** 3 new requests per customer per hour, at most 20 online orders waiting, 90 MB per file.

### After updating
- Set the shop's MoMo number in Customer portal → Ordering and payments; online ordering stays closed without it.
- Turn it on in Customer portal → Online ordering (Owner/Admin).
- The PC must be on, with PrintFlow open and internet working, for customers to reach the shop.

### Installing
If your browser says the file is not commonly downloaded, choose **Keep**. If Windows shows "Windows protected your PC", choose **More info → Run anyway**.

The installer is about 56 MB bigger than before: it now includes Cloudflare's tunnel program (cloudflared, Apache-2.0).

SHA-256 of the installer: see the download page or `SHA256` below.
