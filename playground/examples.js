// Copyright 2026 Zuhal Karadavut
// SPDX-License-Identifier: Apache-2.0

const SHOP = `CREATE TABLE customers (
  id INTEGER NOT NULL,
  name TEXT NOT NULL
);

CREATE TABLE orders (
  id INTEGER NOT NULL,
  customer_id INTEGER
);`;

const INACTIVE = `-- Customers without an order
SELECT name
FROM customers
WHERE id NOT IN (SELECT customer_id FROM orders);`;

export const EXAMPLES = [
  { name: "NOT IN, and the column may be NULL", dialect: "sqlite", schema: SHOP, queries: INACTIVE },
  {
    name: "NOT IN, and the column is NOT NULL",
    dialect: "sqlite",
    schema: SHOP.replace("customer_id INTEGER", "customer_id INTEGER NOT NULL"),
    queries: INACTIVE,
  },
  {
    name: "NOT NULL in the schema, NULL after a LEFT JOIN",
    dialect: "sqlite",
    schema: `CREATE TABLE customers (id INTEGER NOT NULL);
CREATE TABLE orders (customer_id INTEGER NOT NULL, city TEXT NOT NULL);
CREATE TABLE closed (city TEXT NOT NULL);`,
    queries: `SELECT c.id
FROM customers AS c
LEFT JOIN orders AS o ON o.customer_id = c.id
WHERE o.city NOT IN (SELECT city FROM closed);`,
  },
  {
    name: "COUNT of a column",
    dialect: "sqlite",
    schema: SHOP,
    queries: `SELECT COUNT(id) FROM orders;
SELECT COUNT(customer_id) FROM orders;`,
  },
  {
    name: "A schema from pg_dump",
    dialect: "postgres",
    schema: `CREATE TABLE public.users (
    id bigint NOT NULL,
    email character varying(255)
);

CREATE TABLE public.bans (
    user_id bigint,
    reason text
);

ALTER TABLE ONLY public.users
    ADD CONSTRAINT users_pkey PRIMARY KEY (id);

ALTER TABLE ONLY public.bans
    ALTER COLUMN user_id SET NOT NULL;`,
    queries: `SELECT u.id FROM users u WHERE u.id NOT IN (SELECT b.user_id FROM bans b);
SELECT COUNT(email) FROM users;`,
  },
];
