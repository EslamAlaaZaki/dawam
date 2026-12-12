-- ===== create =====
-- core.fact_sales · DAWAM DDL for Snowflake
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.fact_sales (
    customer_key BIGINT NOT NULL,
    qty INTEGER NOT NULL
);

-- Foreign keys
EXECUTE IMMEDIATE $$
DECLARE
  n INTEGER;
BEGIN
  SELECT COUNT(*) INTO :n FROM (SELECT 1 AS one)
  WHERE NOT EXISTS (SELECT 1 FROM information_schema.table_constraints WHERE table_schema = 'CORE' AND table_name = 'FACT_SALES' AND constraint_name = 'FK_FACT_SALES_CUSTOMER_KEY');
  IF (n = 1) THEN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
  END IF;
END;
$$;

-- ===== add a nullable column =====
-- core.fact_sales · DAWAM DDL for Snowflake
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
EXECUTE IMMEDIATE $$
DECLARE
  n INTEGER;
BEGIN
  SELECT COUNT(*) INTO :n FROM (SELECT 1 AS one)
  WHERE NOT EXISTS (SELECT 1 FROM information_schema.table_constraints WHERE table_schema = 'CORE' AND table_name = 'FACT_SALES' AND constraint_name = 'FK_FACT_SALES_CUSTOMER_KEY');
  IF (n = 1) THEN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
  END IF;
END;
$$;

-- ===== rename it =====
-- core.fact_sales · DAWAM DDL for Snowflake
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Renames
EXECUTE IMMEDIATE $$
DECLARE
  n INTEGER;
BEGIN
  SELECT COUNT(*) INTO :n FROM (SELECT 1 AS one)
  WHERE EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'NOTE')
     AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'REMARK');
  IF (n = 1) THEN
    ALTER TABLE core.fact_sales RENAME COLUMN note TO remark;
  END IF;
END;
$$;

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
EXECUTE IMMEDIATE $$
DECLARE
  n INTEGER;
BEGIN
  SELECT COUNT(*) INTO :n FROM (SELECT 1 AS one)
  WHERE NOT EXISTS (SELECT 1 FROM information_schema.table_constraints WHERE table_schema = 'CORE' AND table_name = 'FACT_SALES' AND constraint_name = 'FK_FACT_SALES_CUSTOMER_KEY');
  IF (n = 1) THEN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
  END IF;
END;
$$;

-- ===== remove it =====
-- core.fact_sales · DAWAM DDL for Snowflake
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
CREATE SCHEMA IF NOT EXISTS core;

CREATE TABLE IF NOT EXISTS core.fact_sales (
    customer_key BIGINT NOT NULL,
    qty INTEGER NOT NULL
);

-- Foreign keys
EXECUTE IMMEDIATE $$
DECLARE
  n INTEGER;
BEGIN
  SELECT COUNT(*) INTO :n FROM (SELECT 1 AS one)
  WHERE NOT EXISTS (SELECT 1 FROM information_schema.table_constraints WHERE table_schema = 'CORE' AND table_name = 'FACT_SALES' AND constraint_name = 'FK_FACT_SALES_CUSTOMER_KEY');
  IF (n = 1) THEN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
  END IF;
END;
$$;

-- ===== re-add the name with another type =====
-- core.fact_sales · DAWAM DDL for Snowflake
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
EXECUTE IMMEDIATE $$
DECLARE
  n INTEGER;
BEGIN
  SELECT COUNT(*) INTO :n FROM (SELECT 1 AS one)
  WHERE EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'NOTE' AND NOT (data_type = 'NUMBER' AND numeric_precision = 38 AND numeric_scale = 0));
  IF (n = 1) THEN
    ALTER TABLE core.fact_sales ALTER COLUMN note SET DATA TYPE INTEGER;
  END IF;
END;
$$;

EXECUTE IMMEDIATE $$
DECLARE
  n INTEGER;
BEGIN
  SELECT COUNT(*) INTO :n FROM (SELECT 1 AS one)
  WHERE EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'NOTE' AND is_nullable = 'NO');
  IF (n = 1) THEN
    ALTER TABLE core.fact_sales ALTER COLUMN note DROP NOT NULL;
  END IF;
END;
$$;

-- Foreign keys
EXECUTE IMMEDIATE $$
DECLARE
  n INTEGER;
BEGIN
  SELECT COUNT(*) INTO :n FROM (SELECT 1 AS one)
  WHERE NOT EXISTS (SELECT 1 FROM information_schema.table_constraints WHERE table_schema = 'CORE' AND table_name = 'FACT_SALES' AND constraint_name = 'FK_FACT_SALES_CUSTOMER_KEY');
  IF (n = 1) THEN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
  END IF;
END;
$$;

-- ===== widen it =====
-- core.fact_sales · DAWAM DDL for Snowflake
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
EXECUTE IMMEDIATE $$
DECLARE
  n INTEGER;
BEGIN
  SELECT COUNT(*) INTO :n FROM (SELECT 1 AS one)
  WHERE EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'NOTE' AND is_nullable = 'NO');
  IF (n = 1) THEN
    ALTER TABLE core.fact_sales ALTER COLUMN note DROP NOT NULL;
  END IF;
END;
$$;

EXECUTE IMMEDIATE $$
DECLARE
  n INTEGER;
BEGIN
  SELECT COUNT(*) INTO :n FROM (SELECT 1 AS one)
  WHERE EXISTS (SELECT 1 FROM information_schema.columns WHERE table_schema = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'NOTE' AND NOT (data_type = 'NUMBER' AND numeric_precision = 38 AND numeric_scale = 0));
  IF (n = 1) THEN
    ALTER TABLE core.fact_sales ALTER COLUMN note SET DATA TYPE BIGINT;
  END IF;
END;
$$;

-- Foreign keys
EXECUTE IMMEDIATE $$
DECLARE
  n INTEGER;
BEGIN
  SELECT COUNT(*) INTO :n FROM (SELECT 1 AS one)
  WHERE NOT EXISTS (SELECT 1 FROM information_schema.table_constraints WHERE table_schema = 'CORE' AND table_name = 'FACT_SALES' AND constraint_name = 'FK_FACT_SALES_CUSTOMER_KEY');
  IF (n = 1) THEN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
  END IF;
END;
$$;
