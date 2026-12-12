-- ===== create =====
-- core.fact_sales · DAWAM DDL for Oracle
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
-- Oracle: schema core is a user; create it first (CREATE USER core ...).

DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_tables WHERE owner = 'CORE' AND table_name = 'FACT_SALES');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'CREATE TABLE core.fact_sales (
        customer_key NUMBER(19) NOT NULL,
        qty NUMBER(10) NOT NULL
    )';
  END IF;
END;
/

-- Foreign keys
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_constraints WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND constraint_name = 'FK_FACT_SALES_CUSTOMER_KEY');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key)';
  END IF;
END;
/

-- Indexes
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_indexes WHERE owner = 'CORE' AND index_name = 'IX_FACT_SALES_CUSTOMER_KEY');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'CREATE INDEX core.ix_fact_sales_customer_key ON core.fact_sales (customer_key)';
  END IF;
END;
/

-- ===== add a nullable column =====
-- core.fact_sales · DAWAM DDL for Oracle
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
-- Oracle: schema core is a user; create it first (CREATE USER core ...).

DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_tables WHERE owner = 'CORE' AND table_name = 'FACT_SALES');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'CREATE TABLE core.fact_sales (
        customer_key NUMBER(19) NOT NULL,
        qty NUMBER(10) NOT NULL,
        note VARCHAR2(20)
    )';
  END IF;
END;
/

-- Columns
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_tab_columns WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'NOTE');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales ADD (note VARCHAR2(20))';
  END IF;
END;
/

-- Foreign keys
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_constraints WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND constraint_name = 'FK_FACT_SALES_CUSTOMER_KEY');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key)';
  END IF;
END;
/

-- Indexes
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_indexes WHERE owner = 'CORE' AND index_name = 'IX_FACT_SALES_CUSTOMER_KEY');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'CREATE INDEX core.ix_fact_sales_customer_key ON core.fact_sales (customer_key)';
  END IF;
END;
/

-- ===== rename it =====
-- core.fact_sales · DAWAM DDL for Oracle
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Renames
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE EXISTS (SELECT 1 FROM all_tab_columns WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'NOTE')
     AND NOT EXISTS (SELECT 1 FROM all_tab_columns WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'REMARK');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales RENAME COLUMN note TO remark';
  END IF;
END;
/

-- Table
-- Oracle: schema core is a user; create it first (CREATE USER core ...).

DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_tables WHERE owner = 'CORE' AND table_name = 'FACT_SALES');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'CREATE TABLE core.fact_sales (
        customer_key NUMBER(19) NOT NULL,
        qty NUMBER(10) NOT NULL,
        remark VARCHAR2(20)
    )';
  END IF;
END;
/

-- Columns
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_tab_columns WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'REMARK');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales ADD (remark VARCHAR2(20))';
  END IF;
END;
/

-- Foreign keys
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_constraints WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND constraint_name = 'FK_FACT_SALES_CUSTOMER_KEY');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key)';
  END IF;
END;
/

-- Indexes
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_indexes WHERE owner = 'CORE' AND index_name = 'IX_FACT_SALES_CUSTOMER_KEY');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'CREATE INDEX core.ix_fact_sales_customer_key ON core.fact_sales (customer_key)';
  END IF;
END;
/

-- ===== remove it =====
-- core.fact_sales · DAWAM DDL for Oracle
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
-- Oracle: schema core is a user; create it first (CREATE USER core ...).

DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_tables WHERE owner = 'CORE' AND table_name = 'FACT_SALES');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'CREATE TABLE core.fact_sales (
        customer_key NUMBER(19) NOT NULL,
        qty NUMBER(10) NOT NULL
    )';
  END IF;
END;
/

-- Foreign keys
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_constraints WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND constraint_name = 'FK_FACT_SALES_CUSTOMER_KEY');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key)';
  END IF;
END;
/

-- Indexes
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_indexes WHERE owner = 'CORE' AND index_name = 'IX_FACT_SALES_CUSTOMER_KEY');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'CREATE INDEX core.ix_fact_sales_customer_key ON core.fact_sales (customer_key)';
  END IF;
END;
/

-- ===== re-add the name with another type =====
-- core.fact_sales · DAWAM DDL for Oracle
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
-- Oracle: schema core is a user; create it first (CREATE USER core ...).

DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_tables WHERE owner = 'CORE' AND table_name = 'FACT_SALES');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'CREATE TABLE core.fact_sales (
        customer_key NUMBER(19) NOT NULL,
        qty NUMBER(10) NOT NULL,
        note NUMBER(10)
    )';
  END IF;
END;
/

-- Columns
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_tab_columns WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'NOTE');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales ADD (note NUMBER(10))';
  END IF;
END;
/

-- Types and nullability
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE EXISTS (SELECT 1 FROM all_tab_columns WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'NOTE' AND NOT (data_type = 'NUMBER' AND data_precision = 10 AND NVL(data_scale, 0) = 0));
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales MODIFY (note NUMBER(10))';
  END IF;
END;
/

DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE EXISTS (SELECT 1 FROM all_tab_columns WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'NOTE' AND nullable = 'N');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales MODIFY (note NULL)';
  END IF;
END;
/

-- Foreign keys
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_constraints WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND constraint_name = 'FK_FACT_SALES_CUSTOMER_KEY');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key)';
  END IF;
END;
/

-- Indexes
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_indexes WHERE owner = 'CORE' AND index_name = 'IX_FACT_SALES_CUSTOMER_KEY');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'CREATE INDEX core.ix_fact_sales_customer_key ON core.fact_sales (customer_key)';
  END IF;
END;
/

-- ===== widen it =====
-- core.fact_sales · DAWAM DDL for Oracle
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
-- Oracle: schema core is a user; create it first (CREATE USER core ...).

DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_tables WHERE owner = 'CORE' AND table_name = 'FACT_SALES');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'CREATE TABLE core.fact_sales (
        customer_key NUMBER(19) NOT NULL,
        qty NUMBER(10) NOT NULL,
        note NUMBER(19)
    )';
  END IF;
END;
/

-- Columns
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_tab_columns WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'NOTE');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales ADD (note NUMBER(19))';
  END IF;
END;
/

-- Types and nullability
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE EXISTS (SELECT 1 FROM all_tab_columns WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'NOTE' AND nullable = 'N');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales MODIFY (note NULL)';
  END IF;
END;
/

DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE EXISTS (SELECT 1 FROM all_tab_columns WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND column_name = 'NOTE' AND NOT (data_type = 'NUMBER' AND data_precision = 19 AND NVL(data_scale, 0) = 0));
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales MODIFY (note NUMBER(19))';
  END IF;
END;
/

-- Foreign keys
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_constraints WHERE owner = 'CORE' AND table_name = 'FACT_SALES' AND constraint_name = 'FK_FACT_SALES_CUSTOMER_KEY');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key)';
  END IF;
END;
/

-- Indexes
DECLARE
  n NUMBER;
BEGIN
  SELECT COUNT(*) INTO n FROM dual
  WHERE NOT EXISTS (SELECT 1 FROM all_indexes WHERE owner = 'CORE' AND index_name = 'IX_FACT_SALES_CUSTOMER_KEY');
  IF n = 1 THEN
    EXECUTE IMMEDIATE 'CREATE INDEX core.ix_fact_sales_customer_key ON core.fact_sales (customer_key)';
  END IF;
END;
/
