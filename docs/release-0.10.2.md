# PrintFlow 0.10.2: online ordering settings

Follow-up to 0.10.1, from the owner's testing: two PrintFlows (or two shops) on one PC cannot both be online on
port 8381, and the Online ordering tab was hard to use.

## What changed since 0.10.1
- **Port on this PC** in Customer portal → Online ordering → Settings (Owner/Admin). The backend already stored
  the port; the screen now sends it. A busy port (`listen_error = cannot_listen`) shows "port N is already in use
  on this PC … choose another port, for example N+1" instead of "not running".
- The online port is refused if it is the Wi-Fi portal's (`port_used_by_wifi_portal`), and the Wi-Fi portal's port
  is refused if it is the online one (`port_used_by_online_ordering`). Unchanged ports are not re-checked.
- The Tunnel token box shows as soon as Live is ticked (before saving); guide step 3 says so.
- Layout: the Test/Live choice uses the app's choice group (normal radio buttons with a title and a grey line
  each) instead of text-box styling; the go-live guide sits in its own panel.

No database change (head stays 0022).

## Verification
- New tests: the Owner/Admin chooses the port (cashier refused, left out = kept, out of range and the Wi-Fi port
  refused, and the Wi-Fi portal refused the online port); a busy port reports `cannot_listen` and another port
  works. Online portal, tunnel and Wi-Fi portal suites passed. Mutation check: switching off the Wi-Fi-port rule
  fails the test.
- Real app (throwaway test shop, real Quick Tunnel, the installed PrintFlow holding 8381): the busy-port message
  showed; typing 8382 and saving turned the status green and the new link opened through Cloudflare; 8380 was
  refused. Ticking Live showed the token box, ticking Test hid it, and a status refresh did not reset it.
