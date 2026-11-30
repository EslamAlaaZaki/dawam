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

type Flagged = Pick<StagingMappingColumn, "review_flags" | "edited_fields">;

/**
 * The flags still open: saving the flagged field (the type, or the name) resolves one, and
 * so does keeping the generated value (the flag is marked reviewed).
 */
export const openFlags = (object: Flagged) =>
  object.review_flags.filter(
    (f) =>
      !f.reviewed_at &&
      !object.edited_fields.includes(isTypeFlag(f.code) ? "data_type" : "name"),
  );

/** Whether a flag was kept as generated. */
export const hasKeptFlags = (object: Pick<Flagged, "review_flags">) =>
  object.review_flags.some((f) => f.reviewed_at);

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
