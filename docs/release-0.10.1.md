# PrintFlow 0.10.1: online orders work like Wi-Fi and phone orders

The owner's correction to W3 (0.8.0): online orders were locked until paid in full by MoMo, which was not the
intention. An online order must act exactly like a Wi-Fi or phone order. Accountability comes from what every order
already has: each print recorded with its price (reprints as reprints), printed-but-unpaid orders on the dashboard
and in the staff report, and the end-of-day hand-over and admin money check (0.10.0). The owner also chose to offer
cash to online customers.

## What changed since 0.10.0
- **Printing:** the service check that refused printing an unpaid online order is gone, and migration 0022 drops
  the two database triggers that did the same. Online orders print as soon as they are accepted.
- **Paying:** online customers choose cash at the counter or MoMo, as on the Wi-Fi portal. A MoMo number is no
  longer needed to open online ordering. A customer paying by MoMo can still type the transaction ID on the
  tracking page; staff see it on the order and check it before recording the payment.
- **Wording:** the customer pages, the tracking page, the order's payment panel and the Online ordering tab no
  longer say an online order is printed only once paid. The online pages' footer says "order online, collect at
  the shop" instead of "works on the shop's Wi-Fi only" (the online pages always arrive over HTTPS through
  Cloudflare; the Wi-Fi portal is plain HTTP on the shop's network).

## Database
- **0022** drops `trg_print_attempts_online_paid` and `trg_print_attempts_online_paid_send` (from 0019). No table
  or row changes; `orders.online`, the MoMo transaction ID columns and the triggers keeping the online mark fixed
  stay. The startup protected-trigger check no longer expects the two dropped triggers.

Rehearsed on a read-only snapshot of the real shop database (backup API, `mode=ro`): 0020 → 0022 (0021 and 0022
together, as the shop PC is still on 0.9.0), row counts and order rows unchanged, every other trigger word for word,
integrity and foreign keys OK, startup checks passed, the real data folder unchanged.

## Verification
- Online payment suite rewritten: online ordering without a MoMo number and paying cash; the MoMo ID still works;
  an online order printed before payment is recorded with its price, listed as printed-but-unpaid, and drops off
  the list once paid in cash. Mutation check: keeping 0019's triggers makes it fail.
- Migrations, pricing database, conventions, online portal, portal orders, print jobs, staff report, money check and
  permissions suites passed.
- Real app (a throwaway test shop, a real Quick Tunnel): online ordering opened without MoMo; the customer chose
  cash; the order was accepted and printed (Microsoft Print to PDF) with nothing paid; the dashboard showed it as
  printed but not paid; cash was taken and the line went away; the customer's page showed paid and ready.

## Known
- Only one shop per PC can be online on the default port 8381; a second PrintFlow (or shop) on the same PC gets
  "the online portal is not running". The port cannot yet be changed in the screens.
