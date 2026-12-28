## PrintFlow 0.10.2

**Download:** `PrintFlow-Setup.exe` below (Windows 10 or 11, 64-bit). Already using PrintFlow 0.6.0 or later? It updates itself from **Settings → Updates**.

### Improved: online ordering settings
- **Port on this PC.** Running two shops on one PC and both online? Give each its own port under Customer portal → Online ordering → Settings. When the port is already taken, the status now says so plainly and suggests another (before, it only said the online portal was not running). In Live mode, change the port in Cloudflare's public hostname too.
- The online port can never be the Wi-Fi portal's port, and the Wi-Fi portal cannot take the online port.
- **Tunnel token box at once.** Tick **Live** and the Tunnel token box appears, so you can paste Cloudflare's command before saving. The go-live guide says so.
- **Tidier tab.** Clear Test and Live choices with a short explanation each, and the go-live guide in its own panel.

### Updating from 0.10.0 or 0.9.0?
This also brings **0.10.1**: online orders are printed and paid exactly like Wi-Fi and phone orders (cash at the counter or MoMo; printing no longer waits for payment), and from 0.9.0 the **0.10.0 admin money check** (staff press **Hand over my money**; the Owner/Admin counts and accepts in **Business → Money check**). Full notes: [0.10.1](https://github.com/josephamuasi001/printflow-releases/releases/tag/v0.10.1) and [0.10.0](https://github.com/josephamuasi001/printflow-releases/releases/tag/v0.10.0).

### Installing
If your browser says the file is not commonly downloaded, choose **Keep**. If Windows shows "Windows protected your PC", choose **More info → Run anyway**.

SHA-256 of the installer: see the download page or `SHA256` below.
