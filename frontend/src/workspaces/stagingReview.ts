import type {
  StagingMappingColumn,
  StagingMappingTable,
} from "../api/mappings";

const FLAG_LABELS: Record<string, string> = {
  placeholder: "Placeholder name",
  truncated: "Truncated",
  collision: "Collision",
  lossy_type: "Lossy type",
  fallback_type: "Fallback type",
};

const TYPE_FLAGS = ["lossy_type", "fallback_type"];

export const flagLabel = (code: string) => FLAG_LABELS[code] ?? code;

export const isTypeFlag = (code: string) => TYPE_FLAGS.includes(code);

/** The flags still open: saving the flagged field (the type, or the name) resolves one. */
export const openFlags = (column: StagingMappingColumn) =>
  column.review_flags.filter(
    (f) =>
      !column.edited_fields.includes(isTypeFlag(f.code) ? "data_type" : "name"),
  );

/** A naming issue as a badge: the API's violation, worded for the page. */
export const namingLabel = (v: {
  code: "case_style" | "prefix" | "length";
  expected: string;
}) =>
  v.code === "prefix"
    ? `No ${v.expected} prefix`
    : v.code === "length"
      ? `Over ${v.expected} bytes`
      : "Not lower case";

/** Everything a column has to review: open flags, a removed source, naming issues. */
export const reviewLabels = (column: StagingMappingColumn): string[] => [
  ...openFlags(column).map((f) => flagLabel(f.code)),
  ...(column.status === "source_removed" ? ["Source removed"] : []),
  ...column.naming_violations.map(namingLabel),
];

/** The labels of a table's own naming issues. */
export const tableNaming = (table: StagingMappingTable): string[] =>
  table.naming_violations.map(namingLabel);
