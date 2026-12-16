# Phase 10: Direct costs and reports

## Direct-cost lists

Owner/Admin staff manage private, versioned direct costs from **Pricing → Direct costs**. A draft starts empty or copies the current published version. Rates use the service's configured choices, quantities, tiers, add-ons, and minimums; PrintFlow does not seed cost amounts. Publishing assigns a version and freezes it.

When a priced order line is created, PrintFlow snapshots its direct-cost calculation if the current cost list has a matching service and rate. A same-service correction recalculates against the line's original cost-list version. Changing a line's service uses the current cost list. Lines created before Phase 10, and lines without a matching cost, remain uncosted; publishing a later list does not backfill them.

Direct-cost amounts and their API are restricted to Owner/Admin. The customer-facing order, payment, and receipt responses do not include these amounts.

## Reports

Reports are available to Owner/Admin only:

- **Order profit** uses the order creation date, revenue before tax (subtotal plus non-voided surcharges and discounts), and direct-cost snapshots. Estimated gross profit includes only non-cancelled orders with complete costs. Incomplete orders remain visible and are excluded from direct-cost and profit totals; costs are never estimated. Cancelled orders are excluded from order revenue and profit.
- **Cash received** uses each payment's recorded date and method. It reports received, change, and applied amounts separately. Payments on cancelled orders remain in the cash ledger and are flagged; refunds handled outside PrintFlow are not deducted.

These are gross-profit and payment-activity views, not net-profit or bank-reconciliation reports. They do not include overhead, payroll, or refunds.
