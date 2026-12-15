# Phase 9: Payments and receipts

## Confirmed workflow

- Staff can record cash, Mobile Money, and bank-transfer payments in Ghana cedis.
- An order may receive multiple partial payments. Payments are accepted only after all active lines have a price.
- Cash received above the remaining balance is recorded as change; only the remaining balance is applied. Mobile Money and bank-transfer amounts cannot exceed the balance.
- Payment records are append-only and include the tendered amount, change, amount applied, resulting balance, employee, time, method, and receipt number. Request keys prevent a retried submission from recording the same payment twice.
- A recorded payment locks changes to lines, prices, discounts, and surcharges. Order progress and non-price order details remain separate.
- Collection does not require full payment. Cancelled orders cannot receive further payments.
- Refunds are not recorded in PrintFlow in this phase. Paid orders may be cancelled; any refund is handled outside PrintFlow and is not reflected in the payment ledger.
- Receipts are opened and printed only after a staff member explicitly chooses to issue/reprint and then clicks **Print receipt**. Issuance is audited. The receipt uses the generic PrintFlow heading because shop identity details have not been configured.

## API

- `GET /api/v1/payments/orders` lists priced, non-cancelled orders with a balance.
- `GET /api/v1/payments/orders/{order_id}` returns the order balance and immutable payment history.
- `POST /api/v1/payments/orders/{order_id}` records a payment; it requires an `idempotency_key`.
- `POST /api/v1/payments/{payment_id}/receipt` issues receipt data and records the action in audit history.

The backend rechecks permissions and payment rules for every request. `payments.record` and `receipts.issue` remain separate permissions.

## Manual check

1. Open **Payments & receipts** and select a priced order with a balance.
2. Record a partial Mobile Money payment; confirm the balance decreases and the order status does not change.
3. If available, collect the order while it still has a balance and confirm it remains listed as payable.
4. Record a cash amount above the remaining balance; confirm the ledger and receipt show the correct change and applied amount.
5. Issue a receipt, inspect its figures, then click **Print receipt** and confirm the Windows print dialog opens. Printing should not happen before that click.
6. Try an over-balance bank transfer and a total-affecting order edit after a payment; both should be rejected.
7. Cancel a partly paid order and confirm its payment history remains. Any refund must be handled outside PrintFlow.
