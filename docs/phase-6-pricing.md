# PrintFlow – Phase 6: Pricing

Phase 6 adds prices. The Owner/Admin keeps a catalogue of services and
publishes versioned price lists. Order lines are priced with a service, and
orders get totals, discounts and surcharges. The customer can be given a
printable price summary.

**Not in Phase 6:** quotations (postponed by the owner), payments and receipts
(Phase 9), internal costs and profit reports (Phase 10).

| Milestone | Content | Commit |
|---|---|---|
| M1 | Pricing backend: migration `0005`, catalogue, versioned price lists, calculation engine, API | `d3fe547` |
| M2 | Prices on orders: migration `0006`, line snapshots, totals, adjustments, price summary | `c3ce4f1`, `07a2b1c`, `af17701` |
| M3 | Pricing screens | (M3 commits) |
| M4 | Order screens with prices, removal of on-screen approval, this document | (this commit) |

The Owner/Admin can enter prices manually in **Pricing** or, on a completely
empty pricing setup, add the optional starter catalogue. It creates an
unpublished draft with only the confirmed standard-bond printing rates:

| Paper size | Black & white (per side) | Colour (per side) |
|---|---:|---:|
| A4 | GH₵0.70 | GH₵2.00 |
| A3 | GH₵1.00 | GH₵4.00 |
| A2 | GH₵1.50 | Not configured |

Other service prices, non-standard paper surcharges and taxes remain unset.
The draft cannot be published until required services are configured and
priced. The starter action does not change an existing catalogue or price
list. Values in automated tests remain illustrative.

## 1. Business rules (decided by the owner)

| Topic | Rule |
|---|---|
| Money | Whole pesewas (integers) everywhere; `Decimal` inside calculations; each amount rounded half-up to the pesewa. No cash rounding. Never floating point. |
| Printing | Charged **per printed side** by paper size and colour; a paper surcharge **per physical sheet** for papers other than the standard one (bond). 5 pages double-sided = 5 sides on 3 sheets. Staff type the page count. |
| Custom paper sizes | Defined by the Owner (width × height in mm) and priced by area. |
| Other methods | Per unit (scanning, typing, editing, lamination; decimals allowed where the service says so), by page range (binding), by area with a minimum billable area (banners: 0.5 m² to start), packages (academic projects, with listed components). |
| Extras | Flat fee, per item (eyelets) or per metre (hemming). |
| Minimum charge | Optional, per service. No order minimum. |
| Taxes | Supported, none configured (VAT, NHIL and GETFund are not assumed). |
| Price lists | One draft at a time; publishing creates a numbered version that can never change. New work uses the newest published list. |
| Corrections | Correcting a priced line on the same service keeps the line's **original** price list. Choosing another service is new work and uses the newest list. |
| Unpriced lines | Allowed (orders from Phase 5, or before prices are published). The order then has no total until every active line is priced. |
| Discounts | No automatic discounts. Every adjustment needs a reason. A cashier may give **percentage discounts up to 10 % of the subtotal in total** (configurable). Fixed-amount discounts, surcharges and anything above the limit are added by an **Owner/Admin signed in on their own account** (decision 13). Adjustments are voided, never edited or deleted. The total never goes below zero. |
| Who sees prices | Owner/Admin and cashiers. **Operators see no prices at all.** |
| Customer summary | Items, quantities, rates, discounts, taxes and total. Never staff reasons, internal notes, phone numbers or staff names. Printed with the Windows print dialog (which also offers "Save as PDF"). |

## 2. Tables

| Migration | Tables |
|---|---|
| `0005_pricing` | `services`, `service_options`, `service_choices`, `service_addons`, `price_list_versions`, `price_list_service_terms`, `price_rates`, `price_list_taxes` |
| `0006_order_pricing` | `order_lines` rebuilt with the price snapshot columns (service, price list version, inputs, breakdown, subtotal); totals on `orders` (a CHECK makes total = subtotal + adjustments + tax); `order_adjustments` |

Database triggers (checked at every start-up) make published price lists and
everything in them unchangeable, stop catalogue rows from being deleted, and
let an adjustment change only once: to be voided. As with the audit log,
triggers are not absolute protection against someone with direct access to
the database file.

`order_adjustments.approved_by_employee_id` and `void_approved_by_employee_id`
were added in `0006` for an "approve on the cashier's screen" flow that the
owner decided against in M4. They are always empty; they were kept so that no
new migration was needed.

## 3. Permissions

| Permission | Owner/Admin | Cashier | Operator |
|---|---|---|---|
| `pricing.view`: catalogue, current price list, calculator, prices on orders, price summary | ✔ | ✔ | |
| `pricing.manage`: services, drafts, publishing, history, pricing settings | ✔ | | |
| `orders.adjust`: discounts within the cashier limit, voiding discounts | ✔ | ✔ | |
| `orders.adjust_unlimited`: any discount, fixed amounts, surcharges, voiding surcharges | ✔ | | |

The backend checks every request. Responses for operators contain no price
fields at all.

## 4. Routes

- Catalogue and price lists: `/api/v1/pricing/...`; see the table at the top
  of `backend/app/api/v1/pricing.py`.
- `POST /api/v1/pricing/starter-catalogue` (Owner/Admin): on an empty pricing
  setup only, create the starter services and draft with confirmed printing
  rates. It never publishes the draft or changes existing pricing.
- Calculation (nothing saved): `POST /api/v1/pricing/calculate` (current
  list), `POST /api/v1/pricing/price-lists/draft/calculate` (draft,
  Owner/Admin).
- Settings: `GET`/`PUT /api/v1/settings/pricing` (cashier discount limit).
- Orders: lines accept `pricing` (service, choices, pages, sizes, extras) on
  create, add and change. New: `POST /orders/{id}/adjustments`,
  `POST /orders/{id}/adjustments/{adjustment}/void`,
  `GET /orders/{id}/price-summary`.
- Adjustments above what the employee may do answer **403
  `owner_admin_required`**. There is no `approval` field: sending one is
  refused (422) before anything is checked, so an admin password is only
  ever typed on the sign-in screen.

## 5. Screens

**Pricing** (sidebar, Work group):

- *Owner/Admin*: On an empty pricing setup, an optional starter action creates
  the initial catalogue and a draft with confirmed printing rates. Services
  (options, choices, extras), Draft price list (a grid
  of prices per combination; an empty box means "not offered"), review and
  publish (shows every change against the current list), Current prices,
  History, Calculator (current or draft), Settings (cashier discount limit).
- *Cashier*: Price list (read-only) and Calculator.

**Orders**:

- Each line has a **Service** choice ("No service" keeps it unpriced, with
  its colour), then that service's options, pages and sides, sizes in metres,
  quantity and extras. While staff type, the screen shows the backend's
  **estimate** for the line. Saving prices the line again in the backend; if
  the price differs from the estimate (a new price list was published
  meanwhile, or a correction kept the original list), a notice says so.
- The order page shows each line's price with its breakdown, the order's
  subtotal, discounts and surcharges (with reasons for staff), taxes and
  total. Cashiers see their limit; above it the backend explains that an
  Owner/Admin must sign in and do it.
- **Customer price summary** opens a clean page with a **Print** button.
- The order list has a **Total** column for employees who see prices.

The screens never calculate a price: they only show what the backend returns.
`src/utils/money.ts` only formats whole pesewas as "GH₵1,234.56".

## 6. Tests

- Backend: `test_money.py`, `test_pricing_engine.py`, `test_pricing_api.py`,
  `test_pricing_database.py`, `test_order_pricing.py`,
  `test_order_adjustments.py`, `test_order_pricing_database.py`, plus the
  permission, migration and convention guards.
- Browser (headless Edge, development and production CSP): the pricing screens
  (M3) and the order screens with prices (M4).

## 7. Known limitations

- Quotations are postponed. The calculator gives unsaved estimates meanwhile.
- The customer summary has no shop name, address or logo yet: shop details
  arrive with the Settings section.
- Printing was checked in a browser; it should be checked once inside the
  installed PrintFlow window (Tauri/WebView2) before going live.
- A pricing error on save does not say which line caused it; each line shows
  its own estimate (and any problem) before saving.
