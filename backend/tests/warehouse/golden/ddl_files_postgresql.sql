-- ===== create =====
-- core.fact_sales · DAWAM DDL for PostgreSQL
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.fact_sales (
    customer_key BIGINT NOT NULL,
    qty INTEGER NOT NULL
);

-- Foreign keys
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_fact_sales_customer_key' AND conrelid = to_regclass('core.fact_sales')) THEN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
  END IF;
END $$;

-- Indexes
CREATE INDEX IF NOT EXISTS ix_fact_sales_customer_key ON core.fact_sales (customer_key);

-- ===== add a nullable column =====
-- core.fact_sales · DAWAM DDL for PostgreSQL
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.fact_sales (
    customer_key BIGINT NOT NULL,
    qty INTEGER NOT NULL,
    note VARCHAR(20)
);

-- Columns
ALTER TABLE core.fact_sales ADD COLUMN IF NOT EXISTS note VARCHAR(20);

-- Foreign keys
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_fact_sales_customer_key' AND conrelid = to_regclass('core.fact_sales')) THEN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
  END IF;
END $$;

-- Indexes
CREATE INDEX IF NOT EXISTS ix_fact_sales_customer_key ON core.fact_sales (customer_key);

-- ===== rename it =====
-- core.fact_sales · DAWAM DDL for PostgreSQL
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Renames
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'core' AND table_name = 'fact_sales' AND column_name = 'note')
     AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'core' AND table_name = 'fact_sales' AND column_name = 'remark') THEN
    ALTER TABLE core.fact_sales RENAME COLUMN note TO remark;
  END IF;
END $$;

-- Table
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.fact_sales (
    customer_key BIGINT NOT NULL,
    qty INTEGER NOT NULL,
    remark VARCHAR(20)
);

-- Columns
ALTER TABLE core.fact_sales ADD COLUMN IF NOT EXISTS remark VARCHAR(20);

-- Foreign keys
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_fact_sales_customer_key' AND conrelid = to_regclass('core.fact_sales')) THEN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
  END IF;
END $$;

-- Indexes
CREATE INDEX IF NOT EXISTS ix_fact_sales_customer_key ON core.fact_sales (customer_key);

-- ===== remove it =====
-- core.fact_sales · DAWAM DDL for PostgreSQL
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.fact_sales (
    customer_key BIGINT NOT NULL,
    qty INTEGER NOT NULL
);

-- Foreign keys
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_fact_sales_customer_key' AND conrelid = to_regclass('core.fact_sales')) THEN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
  END IF;
END $$;

-- Indexes
CREATE INDEX IF NOT EXISTS ix_fact_sales_customer_key ON core.fact_sales (customer_key);

-- ===== re-add the name with another type =====
-- core.fact_sales · DAWAM DDL for PostgreSQL
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.fact_sales (
    customer_key BIGINT NOT NULL,
    qty INTEGER NOT NULL,
    note INTEGER
);

-- Columns
ALTER TABLE core.fact_sales ADD COLUMN IF NOT EXISTS note INTEGER;

-- Types and nullability
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass('core.fact_sales') AND attname = 'note' AND NOT attisdropped AND format_type(atttypid, atttypmod) <> 'integer') THEN
    ALTER TABLE core.fact_sales ALTER COLUMN note TYPE INTEGER USING note::INTEGER;
  END IF;
END $$;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'core' AND table_name = 'fact_sales' AND column_name = 'note' AND is_nullable = 'NO') THEN
    ALTER TABLE core.fact_sales ALTER COLUMN note DROP NOT NULL;
  END IF;
END $$;

-- Foreign keys
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_fact_sales_customer_key' AND conrelid = to_regclass('core.fact_sales')) THEN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
  END IF;
END $$;

-- Indexes
CREATE INDEX IF NOT EXISTS ix_fact_sales_customer_key ON core.fact_sales (customer_key);

-- ===== widen it =====
-- core.fact_sales · DAWAM DDL for PostgreSQL
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.fact_sales (
    customer_key BIGINT NOT NULL,
    qty INTEGER NOT NULL,
    note BIGINT
);

-- Columns
ALTER TABLE core.fact_sales ADD COLUMN IF NOT EXISTS note BIGINT;

-- Types and nullability
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'core' AND table_name = 'fact_sales' AND column_name = 'note' AND is_nullable = 'NO') THEN
    ALTER TABLE core.fact_sales ALTER COLUMN note DROP NOT NULL;
  END IF;
END $$;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_attribute WHERE attrelid = to_regclass('core.fact_sales') AND attname = 'note' AND NOT attisdropped AND format_type(atttypid, atttypmod) <> 'bigint') THEN
    ALTER TABLE core.fact_sales ALTER COLUMN note TYPE BIGINT USING note::BIGINT;
  END IF;
END $$;

-- Foreign keys
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_fact_sales_customer_key' AND conrelid = to_regclass('core.fact_sales')) THEN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
  END IF;
END $$;

-- Indexes
CREATE INDEX IF NOT EXISTS ix_fact_sales_customer_key ON core.fact_sales (customer_key);
