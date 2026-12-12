-- ===== create =====
-- core.fact_sales · DAWAM DDL for SQL Server
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
IF NOT EXISTS (SELECT 1 FROM sys.schemas WHERE name = N'core')
    EXEC('CREATE SCHEMA core');
GO

IF OBJECT_ID(N'core.fact_sales', N'U') IS NULL
CREATE TABLE core.fact_sales (
    customer_key BIGINT NOT NULL,
    qty INT NOT NULL
);
GO

-- Foreign keys
IF NOT EXISTS (SELECT 1 FROM sys.objects WHERE name = N'fk_fact_sales_customer_key' AND parent_object_id = OBJECT_ID(N'core.fact_sales'))
BEGIN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
END;
GO

-- Indexes
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'core.fact_sales') AND name = N'ix_fact_sales_customer_key')
    CREATE INDEX ix_fact_sales_customer_key ON core.fact_sales (customer_key);
GO

-- ===== add a nullable column =====
-- core.fact_sales · DAWAM DDL for SQL Server
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
IF NOT EXISTS (SELECT 1 FROM sys.schemas WHERE name = N'core')
    EXEC('CREATE SCHEMA core');
GO

IF OBJECT_ID(N'core.fact_sales', N'U') IS NULL
CREATE TABLE core.fact_sales (
    customer_key BIGINT NOT NULL,
    qty INT NOT NULL,
    note NVARCHAR(20)
);
GO

-- Columns
IF COL_LENGTH(N'core.fact_sales', N'note') IS NULL
    ALTER TABLE core.fact_sales ADD note NVARCHAR(20);
GO

-- Foreign keys
IF NOT EXISTS (SELECT 1 FROM sys.objects WHERE name = N'fk_fact_sales_customer_key' AND parent_object_id = OBJECT_ID(N'core.fact_sales'))
BEGIN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
END;
GO

-- Indexes
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'core.fact_sales') AND name = N'ix_fact_sales_customer_key')
    CREATE INDEX ix_fact_sales_customer_key ON core.fact_sales (customer_key);
GO

-- ===== rename it =====
-- core.fact_sales · DAWAM DDL for SQL Server
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Renames
IF EXISTS (SELECT 1 FROM sys.columns WHERE object_id = OBJECT_ID(N'core.fact_sales') AND name = N'note')
     AND NOT EXISTS (SELECT 1 FROM sys.columns WHERE object_id = OBJECT_ID(N'core.fact_sales') AND name = N'remark')
BEGIN
    EXEC sp_rename N'core.fact_sales.note', N'remark', N'COLUMN';
END;
GO

-- Table
IF NOT EXISTS (SELECT 1 FROM sys.schemas WHERE name = N'core')
    EXEC('CREATE SCHEMA core');
GO

IF OBJECT_ID(N'core.fact_sales', N'U') IS NULL
CREATE TABLE core.fact_sales (
    customer_key BIGINT NOT NULL,
    qty INT NOT NULL,
    remark NVARCHAR(20)
);
GO

-- Columns
IF COL_LENGTH(N'core.fact_sales', N'remark') IS NULL
    ALTER TABLE core.fact_sales ADD remark NVARCHAR(20);
GO

-- Foreign keys
IF NOT EXISTS (SELECT 1 FROM sys.objects WHERE name = N'fk_fact_sales_customer_key' AND parent_object_id = OBJECT_ID(N'core.fact_sales'))
BEGIN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
END;
GO

-- Indexes
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'core.fact_sales') AND name = N'ix_fact_sales_customer_key')
    CREATE INDEX ix_fact_sales_customer_key ON core.fact_sales (customer_key);
GO

-- ===== remove it =====
-- core.fact_sales · DAWAM DDL for SQL Server
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
IF NOT EXISTS (SELECT 1 FROM sys.schemas WHERE name = N'core')
    EXEC('CREATE SCHEMA core');
GO

IF OBJECT_ID(N'core.fact_sales', N'U') IS NULL
CREATE TABLE core.fact_sales (
    customer_key BIGINT NOT NULL,
    qty INT NOT NULL
);
GO

-- Foreign keys
IF NOT EXISTS (SELECT 1 FROM sys.objects WHERE name = N'fk_fact_sales_customer_key' AND parent_object_id = OBJECT_ID(N'core.fact_sales'))
BEGIN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
END;
GO

-- Indexes
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'core.fact_sales') AND name = N'ix_fact_sales_customer_key')
    CREATE INDEX ix_fact_sales_customer_key ON core.fact_sales (customer_key);
GO

-- ===== re-add the name with another type =====
-- core.fact_sales · DAWAM DDL for SQL Server
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
IF NOT EXISTS (SELECT 1 FROM sys.schemas WHERE name = N'core')
    EXEC('CREATE SCHEMA core');
GO

IF OBJECT_ID(N'core.fact_sales', N'U') IS NULL
CREATE TABLE core.fact_sales (
    customer_key BIGINT NOT NULL,
    qty INT NOT NULL,
    note INT
);
GO

-- Columns
IF COL_LENGTH(N'core.fact_sales', N'note') IS NULL
    ALTER TABLE core.fact_sales ADD note INT;
GO

-- Types and nullability
IF EXISTS (SELECT 1 FROM sys.columns WHERE object_id = OBJECT_ID(N'core.fact_sales') AND name = N'note' AND NOT (TYPE_NAME(system_type_id) = 'int'))
BEGIN
    ALTER TABLE core.fact_sales ALTER COLUMN note INT NULL;
END;
GO

IF EXISTS (SELECT 1 FROM sys.columns WHERE object_id = OBJECT_ID(N'core.fact_sales') AND name = N'note' AND is_nullable = 0)
BEGIN
    ALTER TABLE core.fact_sales ALTER COLUMN note INT NULL;
END;
GO

-- Foreign keys
IF NOT EXISTS (SELECT 1 FROM sys.objects WHERE name = N'fk_fact_sales_customer_key' AND parent_object_id = OBJECT_ID(N'core.fact_sales'))
BEGIN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
END;
GO

-- Indexes
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'core.fact_sales') AND name = N'ix_fact_sales_customer_key')
    CREATE INDEX ix_fact_sales_customer_key ON core.fact_sales (customer_key);
GO

-- ===== widen it =====
-- core.fact_sales · DAWAM DDL for SQL Server
-- Rerunnable: every statement checks the database first.
-- Run first: core/dim_customer.sql (or run run-all.sql, which runs every file in order).

-- Table
IF NOT EXISTS (SELECT 1 FROM sys.schemas WHERE name = N'core')
    EXEC('CREATE SCHEMA core');
GO

IF OBJECT_ID(N'core.fact_sales', N'U') IS NULL
CREATE TABLE core.fact_sales (
    customer_key BIGINT NOT NULL,
    qty INT NOT NULL,
    note BIGINT
);
GO

-- Columns
IF COL_LENGTH(N'core.fact_sales', N'note') IS NULL
    ALTER TABLE core.fact_sales ADD note BIGINT;
GO

-- Types and nullability
IF EXISTS (SELECT 1 FROM sys.columns WHERE object_id = OBJECT_ID(N'core.fact_sales') AND name = N'note' AND is_nullable = 0)
BEGIN
    ALTER TABLE core.fact_sales ALTER COLUMN note BIGINT NULL;
END;
GO

IF EXISTS (SELECT 1 FROM sys.columns WHERE object_id = OBJECT_ID(N'core.fact_sales') AND name = N'note' AND NOT (TYPE_NAME(system_type_id) = 'bigint'))
BEGIN
    ALTER TABLE core.fact_sales ALTER COLUMN note BIGINT NULL;
END;
GO

-- Foreign keys
IF NOT EXISTS (SELECT 1 FROM sys.objects WHERE name = N'fk_fact_sales_customer_key' AND parent_object_id = OBJECT_ID(N'core.fact_sales'))
BEGIN
    ALTER TABLE core.fact_sales ADD CONSTRAINT fk_fact_sales_customer_key
      FOREIGN KEY (customer_key) REFERENCES core.dim_customer (customer_key);
END;
GO

-- Indexes
IF NOT EXISTS (SELECT 1 FROM sys.indexes WHERE object_id = OBJECT_ID(N'core.fact_sales') AND name = N'ix_fact_sales_customer_key')
    CREATE INDEX ix_fact_sales_customer_key ON core.fact_sales (customer_key);
GO
