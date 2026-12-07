# ETL KPI definitions

These definitions use PostgreSQL and the `commerce` schema in `schema_orders.md`. Unless stated otherwise, the reporting window is half-open: `placed_at >= :start_ts AND placed_at < :end_ts`, with parameters in UTC. Currency is mandatory: calculate each KPI per currency; never combine currencies.

## Revenue

**Definition:** gross order value for orders placed in the window and not cancelled or refunded at extraction time. It is an order-booking metric, not cash collected. The extraction uses the current order status, so historical values can change after a later cancellation.

```sql
SELECT o.currency,
       SUM(o.subtotal + o.tax_amount + o.shipping_amount - o.discount_amount) AS gross_booked_revenue
FROM commerce.orders AS o
WHERE o.placed_at >= :start_ts
  AND o.placed_at < :end_ts
  AND o.status NOT IN ('cancelled', 'refunded')
GROUP BY o.currency;
```

Orders with zero subtotal are included. `discount_amount` is subtracted once; do not subtract it again from line items in a downstream model.

## Paid order count

**Definition:** distinct orders placed in the window whose current order status is paid, processing, shipped, or delivered. Payment attempts do not multiply the count.

```sql
SELECT o.currency, COUNT(DISTINCT o.order_id) AS paid_order_count
FROM commerce.orders AS o
WHERE o.placed_at >= :start_ts
  AND o.placed_at < :end_ts
  AND o.status IN ('paid', 'processing', 'shipped', 'delivered')
GROUP BY o.currency;
```

## Average order value (AOV)

**Definition:** gross booked revenue divided by paid order count, in the same currency and window. Zero paid orders produce `NULL`, not zero. Numeric division must retain decimal precision.

```sql
WITH paid AS (
    SELECT o.currency,
           SUM(o.subtotal + o.tax_amount + o.shipping_amount - o.discount_amount) AS revenue,
           COUNT(DISTINCT o.order_id) AS order_count
    FROM commerce.orders AS o
    WHERE o.placed_at >= :start_ts
      AND o.placed_at < :end_ts
      AND o.status IN ('paid', 'processing', 'shipped', 'delivered')
    GROUP BY o.currency
)
SELECT currency,
       revenue / NULLIF(order_count, 0)::numeric AS average_order_value
FROM paid;
```

## Captured payment volume

**Definition:** total captured payment amount by `paid_at` time, independent of order placement time. This is settled capture volume before refunds. Multiple captures for one order are summed; failed, authorized, voided, and refunded rows are excluded.

```sql
SELECT p.currency, SUM(p.amount) AS captured_payment_volume
FROM commerce.payments AS p
WHERE p.status = 'captured'
  AND p.paid_at >= :start_ts
  AND p.paid_at < :end_ts
GROUP BY p.currency;
```

The payments table does not record refund amount or refund timestamp. Net captured volume cannot be derived from it; obtain refund adjustments from the refund ledger and subtract them by refund event time.

## New customer count

**Definition:** customers created in the window, regardless of current status. This is account creation, not first-purchase acquisition.

```sql
SELECT COUNT(*) AS new_customer_count
FROM commerce.customers AS c
WHERE c.created_at >= :start_ts
  AND c.created_at < :end_ts;
```

Suspended and deleted accounts remain included because status describes current access, not whether account creation occurred.
