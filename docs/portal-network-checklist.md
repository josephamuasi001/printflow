# Phone portal: network checklist and acceptance test

For the Owner, on the shop PC. Do this once after installing PrintFlow 0.2.0,
and again if the router, the Wi-Fi or the PC changes. Commands marked
**(administrator)** must be run in PowerShell opened with "Run as
administrator".

Customers' phones reach PrintFlow over the shop's Wi-Fi. Four things must be
right: the Wi-Fi is trusted, the firewall lets only the portal in, the PC's
address never changes, and the router lets phones talk to the PC.

## 1. Use the shop's own password-protected Wi-Fi

- Connect the PC to the shop's Wi-Fi (WPA2 or WPA3 password). Never a guest
  network and never public Wi-Fi.
- Mark it as **Private**: Settings → Network & internet → Wi-Fi → (the shop's
  network) → Network profile type → **Private network**.
- Check:

  ```powershell
  Get-NetConnectionProfile | Select-Object Name, InterfaceAlias, NetworkCategory
  ```

  The shop's Wi-Fi must say `Private`.

## 2. Firewall: let in the portal only, only on Private networks

Find where PrintFlow is installed (shown in Settings → Apps → PrintFlow, or
the folder you chose). The portal runs inside `printflow-backend.exe` in that
folder. Below, replace the path with yours.

1. Remove broad rules Windows may have created when someone clicked "Allow"
   on its pop-up **(administrator)**:

   ```powershell
   Get-NetFirewallRule -DisplayName "printflow-backend.exe" -ErrorAction SilentlyContinue | Remove-NetFirewallRule
   ```

2. Add one narrow rule: this program, TCP port 8380, Private networks only
   **(administrator)**:

   ```powershell
   New-NetFirewallRule -DisplayName "PrintFlow phone portal" -Direction Inbound -Action Allow -Profile Private -Protocol TCP -LocalPort 8380 -Program "C:\Path\To\PrintFlow\printflow-backend.exe"
   ```

   If you change the portal's port in PrintFlow, change `8380` here too.

3. If Windows later shows "Windows Defender Firewall has blocked some
   features" for printflow-backend, tick **Private networks** only, untick
   Public, and click **Allow**.

4. Check:

   ```powershell
   Get-NetFirewallRule -DisplayName "PrintFlow phone portal" | Select-Object DisplayName, Enabled, Action, Profile
   ```

   It must show `True`, `Allow`, `Private`.

If PrintFlow is reinstalled into a different folder, remove the rule
(`Remove-NetFirewallRule -DisplayName "PrintFlow phone portal"`) and add it
again with the new path.

## 3. Router: give the PC a fixed address

The QR code contains the PC's address (for example `192.168.100.183`). If the
router gives the PC a different address another day, the QR code stops
working.

1. Find the PC's Wi-Fi address, its MAC address and the router's address:

   ```powershell
   Get-NetIPConfiguration -InterfaceAlias "Wi-Fi" | Select-Object IPv4Address, IPv4DefaultGateway
   Get-NetAdapter -Name "Wi-Fi" | Select-Object MacAddress
   ```

2. Open the router's admin page in a browser (usually the
   `IPv4DefaultGateway` address) and sign in.
3. Find **DHCP reservation** (also called "address reservation", "static
   lease" or "bind IP to MAC") and reserve the PC's current address for its
   MAC address. Save and restart the router if it asks.
4. In PrintFlow (Owner): Customer portal → Set up and QR code → check that the
   address is the reserved one. Print the QR code again if it changed.

## 4. Router: phones must be able to reach the PC

Some routers and MiFi devices stop connected devices from seeing each other.
In the router's admin page, make sure **client isolation** is off for the
shop's Wi-Fi (also called "AP isolation", "privacy separator" or "station
isolation"). Guest networks usually have it on: do not use them.

## 5. Test from a phone

1. Put a phone on the **shop's Wi-Fi** (not mobile data).
2. Scan the QR code at the counter. The ordering page must open.
3. Turn Wi-Fi off on the phone and try the link on mobile data: it must
   **not** open (the portal is only for the shop's Wi-Fi).

## If the page does not open on the phone

| Check | How |
|-------|-----|
| Portal running | Customer portal → Set up and QR code shows it running, with no error |
| Same Wi-Fi | The phone and the PC are on the same network name |
| Wi-Fi is Private | Section 1 check shows `Private` |
| Firewall rule | Section 2 check; the path matches the installed `printflow-backend.exe` |
| Address unchanged | Section 3: the PC's address equals the one in PrintFlow and the QR code |
| Isolation off | Section 4 in the router |

## 6. Acceptance test with the installed 0.2.0

Use your own name and phone number, never a customer's.

1. **Upgrade:** Windows Settings → Apps shows PrintFlow 0.2.0; the footer of
   PrintFlow's menu shows `PrintFlow 0.2.0 (production)`; the orders and
   documents from before are all there.
2. **Phone order:** from a phone on the shop's Wi-Fi, order one PDF (colour,
   double-sided, 2 copies, with lamination). The price shown before sending
   equals the large total on the tracking page.
3. **Accept:** the order appears under Phone orders; open it, check the name,
   phone and payment choice, press Accept.
4. **Pay:** choose MoMo on the phone; as cashier, record the payment; the
   phone shows Paid.
5. **Walk-in file:** on a counter order with two lines, choose a line under
   "For line" and add a PDF; the file row shows that line's settings.
6. **Older file:** a file from before 0.2.0 shows "Not linked"; choose its
   line.
7. **Print through the checklist** on the real printer: tick each setting
   after setting the printer, Prepare print, set the same values in the
   Windows dialog, print, record the result.
8. **Laminated phone order:** print it; after Confirm printed the reminder
   says to laminate it.
9. **Print queue:** each new attempt shows its confirmed settings.
10. **Operator account:** sees the phone order and the print settings, never
    prices or phone numbers.
11. **Backup:** as Owner, open **Backups** and create a manual backup; it is
    listed as verified.

Write down anything that fails, with a screenshot, before going live.
