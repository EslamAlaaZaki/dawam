# The target platform locks; platform change and mapping import are removed

The maintainer decided (#725, part of #699, removing Change Sets) to lock the target platform once the Data Warehouse has tables or KPI formulas, and to remove the mapping sheet import.

**Why.** No UI ever proposed a platform change, so the platform was already locked in practice behind a message that pointed at a Change Set nobody could create. The mapping sheet could be exported but nothing in the UI uploaded it back.

**What changes.** The platform stays editable (owners only) until the Data Warehouse has tables or KPI formulas; after that the UI shows it read-only ("Locked: the Data Warehouse already has tables or KPI formulas.") and `PATCH /data-warehouse` refuses it with 409 `platform_locked`. The Data Warehouse response carries `platform_locked`.

**What goes.** `POST /data-warehouse/platform-change`, `DwChangeService`, the platform change planners and the SQL transpiling only they used, the `data_warehouse`, `column_mapping_sql` and `manual_review` item handlers, `POST .../mapping-sheet/import` and its service. The migration deletes pending `platform_change` and `import` Change Sets; the origin enum values stay for history. The mapping sheet export is unchanged.
