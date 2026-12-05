"use client";

import type { ReactNode } from "react";

import { MAPPING_TYPE_LABELS, type MappingType } from "../api/mappings";
import { Badge } from "../components/ui/badge";
import { InfoTip, monoClasses } from "./parts";

/** The mapping type pill's wording and tint, as on the Mappings tab. */
const TYPE_LABELS: Record<string, string> = {
  ...MAPPING_TYPE_LABELS,
  lookup: "Lookup",
  system: "System",
  not_in_branch: "Not in branch",
};
const TYPE_TINTS: Partial<Record<string, string>> = {
  derived: "bg-primary-subtle text-primary",
  lookup: "bg-info-subtle text-info-strong",
  unmapped: "bg-warning-subtle text-warning-strong",
  system: "bg-transparent text-muted-foreground ring-1 ring-border-strong ring-inset",
  not_in_branch: "bg-transparent text-muted-foreground ring-1 ring-border ring-inset",
};

export function MappingTypeBadge({ type }: { type: MappingType | string }) {
  return <Badge className={TYPE_TINTS[type]}>{TYPE_LABELS[type] ?? type}</Badge>;
}

/** The Mapping header's ⓘ tooltip: each mapping type and what it does. */
const MAPPING_TIP: readonly [MappingType, string][] = [
  ["direct", "Copies one input column as it is."],
  ["derived", "Computes the value with a SQL expression over one or more inputs."],
  ["constant", "Uses the same fixed value for every row."],
  ["lookup", "Finds the dimension's key from the natural key, such as customer_no. Core facts only."],
  ["not_in_branch", "This branch has no value for the column, so it loads NULL. Another branch fills it."],
  ["unmapped", "Not mapped yet. The column counts as not covered."],
  ["system", "DAWAM fills it: keys, history and audit columns."],
];

/** The Change header's ⓘ tooltip on Mappings > Suggested: each row kind. */
const CHANGE_TIP: readonly [string, "success" | "neutral" | "warning" | "info", string][] = [
  ["New branch", "success", "Adds a branch with all its column mappings."],
  ["New mapping", "success", "Fills a column that is unmapped in an existing branch."],
  [
    "Table rule",
    "info",
    "Sets the integration rule and match keys of a table with two or more branches.",
  ],
  [
    "Change",
    "neutral",
    "A different value for a mapping or table rule. A ⚠ marks one you edited or made by hand: Accept replaces it; Reject keeps it.",
  ],
  [
    "Out of date",
    "warning",
    "The mappings changed since the run, so it no longer applies. You can only reject it.",
  ],
];

function Tip({
  label,
  ariaLabel,
  children,
}: {
  label: string;
  ariaLabel: string;
  children: ReactNode;
}) {
  return (
    <InfoTip label={label} ariaLabel={ariaLabel} contentClassName="max-w-xs font-normal">
      {children}
    </InfoTip>
  );
}

const Lead = ({ term, children }: { term: string; children: ReactNode }) => (
  <p className="m-0">
    <span className="font-semibold">{term}</span>: {children}
  </p>
);

const List = ({ children }: { children: ReactNode }) => (
  <ul className="m-0 flex list-none flex-col gap-1.5 p-0">{children}</ul>
);

export function MappingTip() {
  return (
    <Tip label="Mapping" ariaLabel="What are the mapping types?">
      <Lead term="Mapping">how the column gets its value in this branch.</Lead>
      <List>
        {MAPPING_TIP.map(([type, text]) => (
          <li key={type}>
            <span className="me-1.5">
              <MappingTypeBadge type={type} />
            </span>
            {text}
          </li>
        ))}
      </List>
    </Tip>
  );
}

export function FromTip() {
  return (
    <Tip label="From" ariaLabel="Where does the value come from?">
      <Lead term="From">where the value comes from.</Lead>
      <List>
        <li>
          Inputs are written as <span className={monoClasses}>table.column</span>, from the Layer
          just below: Staging for Core, Core for Mart.
        </li>
        <li>
          A lookup shows the natural-key inputs it matches to find the dimension&apos;s key.
        </li>
        <li>
          Not in branch loads <span className={monoClasses}>NULL</span>; DAWAM fills system
          columns.
        </li>
      </List>
    </Tip>
  );
}

export function BranchesTip() {
  return (
    <Tip label="Branches" ariaLabel="What is a branch?">
      <Lead term="Branches">each branch is one source path that fills this table.</Lead>
      <List>
        <li>
          It reads its <span className="font-semibold">driving input</span> (FROM), with the joins
          and filters shown under the tabs, and builds every column from that source.
        </li>
        <li>
          A table fed by several systems has one branch per system, such as{" "}
          <span className={monoClasses}>cbs_customers</span> and{" "}
          <span className={monoClasses}>crm_contacts</span>. Their rows are combined with UNION
          ALL.
        </li>
        <li>
          A column a branch can&apos;t fill is{" "}
          <span className="me-0.5">
            <MappingTypeBadge type="not_in_branch" />
          </span>
          ; another branch fills it.
        </li>
      </List>
    </Tip>
  );
}

export function RuleTip() {
  return (
    <Tip label="Integration rule" ariaLabel="What is an integration rule?">
      <Lead term="Integration rule">
        how rows from different branches become one, such as which system wins for each column.
      </Lead>
      <p className="m-0">
        Plain text for the people who build the load. Only tables with two or more branches have
        one.
      </p>
    </Tip>
  );
}

export function KeysTip() {
  return (
    <Tip label="Match keys" ariaLabel="What is a match key?">
      <Lead term="Match keys">
        the columns that say two rows from different branches are the same thing, such as{" "}
        <span className={monoClasses}>customer_no</span>.
      </Lead>
      <p className="m-0">
        Rows that match become one row. A row found in one branch only keeps its own row.
      </p>
    </Tip>
  );
}

export function ChangeKindsTip() {
  return (
    <Tip label="Change" ariaLabel="What does each change do?">
      <Lead term="Change">what each suggestion does when you accept it.</Lead>
      <List>
        {CHANGE_TIP.map(([label, variant, text]) => (
          <li key={label}>
            <Badge variant={variant} className="me-1.5">
              {label}
            </Badge>
            {text}
          </li>
        ))}
      </List>
    </Tip>
  );
}

export function NeedsTip() {
  return (
    <Tip label="Needs" ariaLabel="What does a suggestion need?">
      <Lead term="Needs">the waiting suggestions this one depends on.</Lead>
      <List>
        <li>Accept them first: a Table rule needs the branches it combines.</li>
        <li>Rejecting a suggestion also rejects the ones that need it, after you confirm.</li>
      </List>
    </Tip>
  );
}
