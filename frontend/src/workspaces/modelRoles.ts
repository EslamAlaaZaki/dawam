import type { DwColumn } from "../api/dwModel";

/** A column role as the Model page and its diagram show it: the label and its badge. */
export const ROLES: Record<
  DwColumn["role"],
  [string, "pk" | "fk" | "neutral" | "outline"]
> = {
  sk: ["Surrogate key", "pk"],
  nk: ["Natural key", "pk"],
  fk: ["Foreign key", "fk"],
  measure: ["Measure", "neutral"],
  attribute: ["Attribute", "neutral"],
  degenerate_dimension: ["Degenerate dim.", "neutral"],
  audit: ["Audit", "outline"],
  scd_valid_from: ["SCD2 history", "outline"],
  scd_valid_to: ["SCD2 history", "outline"],
  scd_current_flag: ["SCD2 history", "outline"],
  row_hash: ["SCD2 history", "outline"],
};
