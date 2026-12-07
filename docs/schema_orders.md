# Orders database schema

This document is the source of truth for the PostgreSQL OLTP tables used by the order analytics examples. All timestamps are stored in UTC (`timestamptz`). Monetary values are in the currency recorded on the order; do not aggregate across currencies without conversion.

## Schema and tables

```sql
CREATE SCHEMA IF NOT EXISTS commerce;

CREATE TABLE commerce.customers (
    customer_id     bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    email           text NOT NULL,
    full_name       text NOT NULL,
    status          text NOT NULL DEFAULT 'active',
    created_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT customers_email_nonempty CHECK (length(trim(email)) > 0),
    CONSTRAINT customers_email_unique UNIQUE (email),
    CONSTRAINT customers_status_valid CHECK (status IN ('active', 'suspended', 'deleted'))
);

CREATE TABLE commerce.orders (
    order_id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    customer_id     bigint NOT NULL REFERENCES commerce.customers(customer_id),
    order_number    text NOT NULL UNIQUE,
    status          text NOT NULL DEFAULT 'pending',
    currency        char(3) NOT NULL,
    subtotal        numeric(12,2) NOT NULL,
    tax_amount      numeric(12,2) NOT NULL DEFAULT 0,
    shipping_amount numeric(12,2) NOT NULL DEFAULT 0,
    discount_amount numeric(12,2) NOT NULL DEFAULT 0,
    placed_at       timestamptz NOT NULL DEFAULT now(),
    updated_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT orders_status_valid CHECK (status IN ('pending', 'paid', 'processing', 'shipped', 'delivered', 'cancelled', 'refunded')),
    CONSTRAINT orders_currency_uppercase CHECK (currency ~ '^[A-Z]{3}$'),
    CONSTRAINT orders_amounts_nonnegative CHECK (subtotal >= 0 AND tax_amount >= 0 AND shipping_amount >= 0 AND discount_amount >= 0),
    CONSTRAINT orders_discount_within_subtotal CHECK (discount_amount <= subtotal)
);

CREATE TABLE commerce.payments (
    payment_id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    order_id        bigint NOT NULL REFERENCES commerce.orders(order_id),
    provider_ref    text NOT NULL UNIQUE,
    status          text NOT NULL,
    amount          numeric(12,2) NOT NULL,
    currency        char(3) NOT NULL,
    paid_at         timestamptz,
    created_at      timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT payments_status_valid CHECK (status IN ('authorized', 'captured', 'failed', 'voided', 'refunded')),
    CONSTRAINT payments_amount_positive CHECK (amount > 0),
    CONSTRAINT payments_currency_uppercase CHECK (currency ~ '^[A-Z]{3}$'),
    CONSTRAINT payments_paid_at_consistent CHECK ((status IN ('captured', 'refunded')) = (paid_at IS NOT NULL))
);

CREATE INDEX orders_customer_placed_idx ON commerce.orders (customer_id, placed_at DESC);
CREATE INDEX payments_order_status_idx ON commerce.payments (order_id, status);
```

## Semantics and edge cases

- `order_id`, `customer_id`, and `payment_id` are internal keys. Join payments to orders by `order_id`; never infer a join from `order_number` or provider reference.
- `orders.status = 'paid'` is the order lifecycle state. A captured payment is the payment event state. An order can have multiple payment attempts; sum only captured payments when measuring settled cash, and do not count failed attempts as revenue.
- Order gross before payment is `subtotal + tax_amount + shipping_amount - discount_amount`. This is not a settled-payment amount and does not include refunds.
- The schema permits partial captures across multiple rows. A payment row with status `refunded` retains its original amount and `paid_at`; represent refunds as negative adjustments in a separate refund ledger before reporting net cash. Do not subtract a refunded payment row's full amount unless the refund is known to be full.
- Customer email uniqueness is case-sensitive under the default PostgreSQL collation. Applications must normalize email to lowercase before insert; historical mixed-case values must not be silently merged.
- Deleting a referenced customer or order is rejected by the foreign key. Use soft status changes; retention jobs must preserve referenced rows.
- All amount columns use exact decimal arithmetic. Never cast money to floating point. Currency must match across rows before summation; the database does not perform FX conversion.
- `updated_at` is not automatically maintained by PostgreSQL. The writing application must set it on each order update.
