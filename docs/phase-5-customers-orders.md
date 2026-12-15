# PrintFlow – Phase 5: Customers and Orders

Phase 5 lets the front desk record customers, look them up, register print
orders, and move orders through their stages. Each customer's order history
stays visible, and operators see the orders they need to work on.

**Not in Phase 5:** prices and totals (Phase 6), document files (Phase 7),
printing (Phase 8), payments and receipts (Phase 9).

| Milestone | Content | Commit |
|---|---|---|
| M1 | Customers backend: migration `0003`, API, search, archive, tests | `ecbc862` |
| M2 | Orders backend: migration `0004`, order numbers, status workflow, history, operator visibility, tests | `ccc276b` |
| M3 | Customer screens | `077365d` |
| M4 | Order screens and this document | (this commit) |

## 1. Business rules (decided by the owner)

| Topic | Rule |
|---|---|
| Customer details | Full name and phone number, both required. No email. |
| Phone numbers | 9–15 digits, with an optional leading `+`. Spaces, dashes, dots and brackets are allowed. Shown exactly as typed. Several customers may share a number (for example a parent and a student). |
| Walk-ins | An order may have no customer record. A walk-in may have an optional name to call at pickup, never a phone number. |
| Customer categories | Postponed to Phase 6 (they may affect prices). |
| Order number | `PF-{year}-{CODE}-{6 digits}`, e.g. `PF-2026-FAYA-000001`. `FAYA` is the shop code. |
| Stages | Received → In progress → Ready for pickup → Collected, plus Cancelled. |
| Operators | See every open order and the customer's name, never the phone number. |
| Corrections | Cashier and Owner/Admin. After work has started, every change needs a reason. |
| Cancelling | Cashier and Owner/Admin, always with a reason. Cancelled is final. |
| Collection date | Optional; dates before today are refused. Orders can be marked urgent. |
| Order lines | One line per document: description, copies, black and white or colour, optional notes. General notes go on the order. |

## 2. Tables

```
customers 1 ──< 0..n orders               (no customer = walk-in)
orders    1 ──< 1..n order_lines          (at least one active line)
orders    1 ──< n order_events            (history, append-only)
employees 1 ──< customers / orders / order_events   (who created or changed it)
order_number_sequences                    (one counter per year and shop code)
```

All foreign keys are `ON DELETE RESTRICT`: a customer with orders, or an order
with lines or history, cannot be deleted. Customers are archived instead;
orders are cancelled instead.

| Table | Key points |
|---|---|
| `customers` | `full_name` (1–100), `phone` as typed (trimmed, ≤ 30), `phone_digits` (9–15 digits, used for search, **not unique**), `archived_at`. |
| `orders` | UUID primary key; `order_number` unique, plus its parts `number_year`, `number_code`, `number_seq` (unique together). `customer_id` or none, `walk_in_name`, `status`, `is_urgent`, `due_date`, `customer_notes` (≤ 2000), `cancel_reason`, `cancelled_at`, `collected_at`, `status_changed_at`, `version`. |
| `order_lines` | `line_no` (unique per order, never reused), `description` (1–300), `copies` (1–10,000), `colour_mode` (`black_white` / `colour`), `notes` (≤ 1000), `removed_at` (lines are marked removed, never deleted). |
| `order_events` | `event_type`, `from_status`, `to_status`, `reason`, `details` (JSON), `employee_id`, `occurred_at`. Protected by triggers. |
| `order_number_sequences` | `(year, code)` primary key, `last_value` 0–999,999. |

The database itself refuses inconsistent rows with CHECK constraints, for
example a cancelled order without a reason, a collected order without
`collected_at`, or an order number that does not match its parts.

**Phase 7** will attach documents to `order_lines.id`. **Phase 6** added a
service and the price charged to each line, order totals and discounts; lines
created before Phase 6 show "Not priced" rather than an invented price. See
[phase-6-pricing.md](phase-6-pricing.md).

## 3. Order numbers

- The year comes from the order's creation date (UTC, the same as Ghana time).
- The counter starts again at `000001` each year. Numbers are never reused,
  including those of cancelled orders.
- A number is taken inside the same `BEGIN IMMEDIATE` transaction that saves
  the order. SQLite allows one writer at a time, so two cashiers saving at
  the same moment get consecutive numbers. If saving fails, the counter goes
  back too, so no number is skipped. Tested with 40 simultaneous orders.
- After 999,999 orders in one year, new orders are refused
  (`order_numbers_exhausted`); numbers never wrap around.
- **Shop code:** `FAYA` by default. The Owner/Admin can change it on the
  Orders screen (or `PUT /api/v1/settings/order-number-code`) **only until the
  year's first order exists**, so one year never mixes two codes. The default
  is not written to the database until someone changes it.

## 4. Permissions and routes

| Permission | Owner/Admin | Cashier | Operator | Allows |
|---|:-:|:-:|:-:|---|
| `customers.view` | ✔ | ✔ | | list, search and open customers; see phone numbers |
| `customers.manage` | ✔ | ✔ | | add, edit, archive, restore customers |
| `orders.view` | ✔ | ✔ | ✔ | see orders (open ones only without `orders.view_all`) |
| `orders.view_all` | ✔ | ✔ | | also collected and cancelled orders, and a customer's order list |
| `orders.manage` | ✔ | ✔ | | create orders, correct them and their lines |
| `orders.update_status` | ✔ | ✔ | ✔ | move an order between stages (see section 5) |
| `orders.cancel` | ✔ | ✔ | | cancel, with a reason |
| `settings.manage` | ✔ | | | change the shop code |

| Route | Access |
|---|---|
| `GET /api/v1/customers`, `GET /api/v1/customers/{id}` | `customers.view` |
| `POST /api/v1/customers`, `PATCH /api/v1/customers/{id}`, `POST …/archive`, `POST …/unarchive` | `customers.manage` |
| `GET /api/v1/customers/{id}/orders` | `orders.view_all` |
| `GET /api/v1/orders`, `GET /api/v1/orders/{id}`, `GET /api/v1/orders/{id}/history` | `orders.view` |
| `POST /api/v1/orders`, `PATCH /api/v1/orders/{id}` | `orders.manage` |
| `POST /api/v1/orders/{id}/lines`, `PATCH …/lines/{line_id}`, `POST …/lines/{line_id}/remove` | `orders.manage` |
| `POST /api/v1/orders/{id}/status` | `orders.update_status` |
| `POST /api/v1/orders/{id}/cancel` | `orders.cancel` |
| `GET /api/v1/settings/order-number-code` | `orders.manage` |
| `PUT /api/v1/settings/order-number-code` | `settings.manage` |

As in Phase 4, the backend checks every permission on every request, then
again inside the transaction with the employee's current role, so a demoted
employee is refused at once. Hiding buttons in the app is only a convenience.

**Operators:** asking for a collected or cancelled order answers `404`, so an
operator cannot even confirm it exists. Customer phone numbers are left out of
every order response for them, and searching orders by phone number is not
available to them.

## 5. Stages

| From | To | Who | Reason |
|---|---|---|---|
| Received | In progress | Operator, Cashier, Admin | – |
| In progress | Ready for pickup | Operator, Cashier, Admin | – |
| Ready for pickup | Collected | Cashier, Admin | – |
| In progress | Received | Operator, Cashier, Admin | required |
| Ready for pickup | In progress | Operator, Cashier, Admin | required (e.g. a reprint) |
| Collected | Ready for pickup | Owner/Admin only | required (collection marked by mistake) |
| Received, In progress, Ready for pickup | Cancelled | Cashier, Admin | required |
| Cancelled | anything | nobody: create a new order instead | – |

Any other change is refused with `409 invalid_transition`. Every order
response includes an `allowed` block listing what the signed-in employee may
do with it now; the order screen builds its buttons from it.

## 6. Corrections, reasons and two people at once

- **Received:** the cashier can change everything (customer or walk-in name,
  collection date, urgent flag, notes, lines) without a reason.
- **In progress / Ready for pickup:** the same corrections, each with a
  reason of 3–500 characters, kept in the history.
- **Collected / Cancelled:** read-only (`409 order_closed`).
- Removing a line marks it as removed; it stays visible, crossed out, and its
  number is never reused. The last active line cannot be removed; cancel the
  order instead.
- **Two people editing the same order:** every change sends the `version` the
  screen loaded. If someone else saved in between, the backend answers
  `409 order_changed` instead of overwriting their work. The order screen
  then reloads the latest version and says "Someone else changed this order a
  moment ago".

## 7. Privacy

Customer names and phone numbers are personal data.

- They are never written to the log files. The request log records only
  method, path, status and duration; search text travels in the query string,
  which is not logged. Validation errors never repeat what was typed.
- The audit log (`customer.created`, `customer.updated`, …) records only which
  fields changed (`name_changed`, `phone_changed`), never the values.
- The order history records which fields changed and non-personal values
  (line numbers, copies, colour mode, dates, status), never names, phone
  numbers, walk-in names, descriptions or notes. A customer change records the
  customer record IDs only.
- Customer and order responses are sent with `Cache-Control: no-store`.
- Tests check that names, phone numbers and notes appear in neither the log
  files, the audit log, the order history nor the browser console.

**Limit (same as the audit log in Phase 4):** the triggers that make
`order_events` append-only stop accidental or careless changes, but someone
with direct access to the database file can get round them. PrintFlow refuses
to start if the triggers are missing (exit code 6).

## 8. Screens

**Customers** (Owner/Admin and Cashier):
- Search as you type, by part of a name (upper or lower case) or part of a
  phone number; 50 per page.
- Add and edit name and phone. When another customer has the same number, a
  hint lists them; saving is never blocked.
- Archive (with confirmation) and restore. Archived customers are hidden from
  searches and new orders unless "Show archived" is ticked; their orders are
  kept.
- The customer page lists their orders (all stages) and has
  **New order for this customer**.

**Orders** (everyone; what each role sees differs):
- The list shows open orders by default. Cashiers and the Owner/Admin can
  also show all orders or one stage. Filters: urgent only; sort by newest, or
  by urgent first then collection date. Search by order number (whole or the
  end, e.g. `000123` or `123`), customer or walk-in name, or (not operators)
  phone number.
- **New order:** choose a customer (search, or add one on the spot) or
  Walk-in, then one line per document, optional collection date, Urgent, and
  general notes. The order number appears when the order is saved.
- **Order page:** details, a Progress panel with the allowed stage buttons
  (moving back or cancelling asks for a reason), the lines with Edit / Remove
  / Add, Customer and "Collection and notes" panels for corrections, and the
  history with who did what and why.
- **Overdue** is shown on open orders whose collection date has passed.
- The Owner/Admin sees the shop-code panel at the top until the year's first
  order exists.

## 9. Validation summary

| Field | Rule |
|---|---|
| Customer name | 1–100 characters after trimming; extra spaces collapsed |
| Phone | 9–15 digits, optional leading `+`, spaces, dashes, dots, brackets; ≤ 30 characters |
| Walk-in name | optional, ≤ 100 characters; not allowed together with a customer record |
| Customer notes | optional, ≤ 2000 characters |
| Collection date | `YYYY-MM-DD`, not before today |
| Lines | 1–100 active lines |
| Line description | 1–300 characters |
| Copies | whole number 1–10,000 |
| Colour | `black_white` or `colour` |
| Line notes | optional, ≤ 1000 characters |
| Reason | 3–500 characters after trimming |
| Shop code | exactly 4 letters A–Z |

Unknown fields in a request are refused with `422`, so a typo is never silently
ignored.

## 10. Tests

| Suite | What it covers |
|---|---|
| `test_customers.py` | add, edit, archive, restore; the phone rule; shared numbers as a hint; search; paging; permissions; no personal data in logs or audit |
| `test_order_numbers.py` | number format; 40 simultaneous orders; no number lost on failure; year change; the 999,999 limit; database checks; the shop code and its lock |
| `test_orders_workflow.py` | every allowed and refused stage change; reasons; undoing a collection (Admin only); cancelling; stale versions; history |
| `test_orders_editing.py` | input validation; corrections before and after work started; closed orders; conflicts; walk-in / customer switching; line numbering and removal; operators cannot edit; no personal data in history or logs |
| `test_orders_visibility.py` | operators see open orders only and no phones; filters, sorting, paging, search; a customer's order list; signed-out and refused requests; demoted employees; append-only history; startup refuses missing triggers; database checks |
| Browser tests (M3: 45 checks, M4: 78 checks) | run against the built app with the production Content Security Policy: the cashier flow (new customer → order with two lines → stages → collected), a walk-in order, cancelling with a reason, a conflict with another user, filters and search, links between customers and orders, the owner undoing a collection, and the operator's limited view with the backend's refusals |

## 11. Known limitations

- There is no upper limit on how far ahead a collection date can be.
- Name search ignores upper/lower case for A–Z only, not for accented letters
  (an SQLite limitation).
- "Today" for collection dates is the PC's date in the app and the UTC date in
  the backend. They agree in Ghana (UTC all year); a PC set to another time
  zone could disagree near midnight.
- Deleting an order line directly in the database file is not blocked by a
  trigger; PrintFlow itself never deletes lines.
- Marking an order Collected does not yet check payment. That is a Phase 9
  question.
