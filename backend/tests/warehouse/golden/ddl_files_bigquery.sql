-- ===== create =====
-- core.fact_sales · DAWAM DDL for BigQuery
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.fact_sales (
    customer_key INT64 NOT NULL,
    qty INT64 NOT NULL
);

-- Foreign keys
ALTER TABLE core.fact_sales ADD CONSTRAINT IF NOT EXISTS fk_fact_sales_customer_key
  FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key) NOT ENFORCED;

-- ===== add a nullable column =====
-- core.fact_sales · DAWAM DDL for BigQuery
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.fact_sales (
    customer_key INT64 NOT NULL,
    qty INT64 NOT NULL,
    note STRING(20)
);

-- Columns
ALTER TABLE core.fact_sales ADD COLUMN IF NOT EXISTS note STRING(20);

-- Foreign keys
ALTER TABLE core.fact_sales ADD CONSTRAINT IF NOT EXISTS fk_fact_sales_customer_key
  FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key) NOT ENFORCED;

-- ===== rename it =====
-- core.fact_sales · DAWAM DDL for BigQuery
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Renames
IF EXISTS (SELECT 1 FROM core.INFORMATION_SCHEMA.COLUMNS WHERE table_name = 'fact_sales' AND column_name = 'note')
     AND NOT EXISTS (SELECT 1 FROM core.INFORMATION_SCHEMA.COLUMNS WHERE table_name = 'fact_sales' AND column_name = 'remark') THEN
  ALTER TABLE core.fact_sales RENAME COLUMN note TO remark;
END IF;

-- Table
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.fact_sales (
    customer_key INT64 NOT NULL,
    qty INT64 NOT NULL,
    remark STRING(20)
);

-- Columns
ALTER TABLE core.fact_sales ADD COLUMN IF NOT EXISTS remark STRING(20);

-- Foreign keys
ALTER TABLE core.fact_sales ADD CONSTRAINT IF NOT EXISTS fk_fact_sales_customer_key
  FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key) NOT ENFORCED;

-- ===== remove it =====
-- core.fact_sales · DAWAM DDL for BigQuery
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.fact_sales (
    customer_key INT64 NOT NULL,
    qty INT64 NOT NULL
);

-- Foreign keys
ALTER TABLE core.fact_sales ADD CONSTRAINT IF NOT EXISTS fk_fact_sales_customer_key
  FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key) NOT ENFORCED;

-- ===== re-add the name with another type =====
-- core.fact_sales · DAWAM DDL for BigQuery
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.fact_sales (
    customer_key INT64 NOT NULL,
    qty INT64 NOT NULL,
    note INT64
);

-- Columns
ALTER TABLE core.fact_sales ADD COLUMN IF NOT EXISTS note INT64;

-- Types and nullability
IF EXISTS (SELECT 1 FROM core.INFORMATION_SCHEMA.COLUMNS WHERE table_name = 'fact_sales' AND column_name = 'note' AND REPLACE(data_type, ' ', '') <> 'INT64') THEN
  ALTER TABLE core.fact_sales ALTER COLUMN note SET DATA TYPE INT64;
END IF;

IF EXISTS (SELECT 1 FROM core.INFORMATION_SCHEMA.COLUMNS WHERE table_name = 'fact_sales' AND column_name = 'note' AND is_nullable = 'NO') THEN
  ALTER TABLE core.fact_sales ALTER COLUMN note DROP NOT NULL;
END IF;

-- Foreign keys
ALTER TABLE core.fact_sales ADD CONSTRAINT IF NOT EXISTS fk_fact_sales_customer_key
  FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key) NOT ENFORCED;

-- ===== widen it =====
-- core.fact_sales · DAWAM DDL for BigQuery
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.fact_sales (
    customer_key INT64 NOT NULL,
    qty INT64 NOT NULL,
    note INT64
);

-- Columns
ALTER TABLE core.fact_sales ADD COLUMN IF NOT EXISTS note INT64;

-- Types and nullability
IF EXISTS (SELECT 1 FROM core.INFORMATION_SCHEMA.COLUMNS WHERE table_name = 'fact_sales' AND column_name = 'note' AND is_nullable = 'NO') THEN
  ALTER TABLE core.fact_sales ALTER COLUMN note DROP NOT NULL;
END IF;

IF EXISTS (SELECT 1 FROM core.INFORMATION_SCHEMA.COLUMNS WHERE table_name = 'fact_sales' AND column_name = 'note' AND REPLACE(data_type, ' ', '') <> 'INT64') THEN
  ALTER TABLE core.fact_sales ALTER COLUMN note SET DATA TYPE INT64;
END IF;

-- Foreign keys
ALTER TABLE core.fact_sales ADD CONSTRAINT IF NOT EXISTS fk_fact_sales_customer_key
  FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key) NOT ENFORCED;
