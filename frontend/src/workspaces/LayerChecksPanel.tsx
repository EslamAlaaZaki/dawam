"use client";

import {
  ArrowRight,
  ChevronDown,
  CircleCheck,
  CircleMinus,
  CircleX,
  Gauge,
  MessageCircle,
  Pencil,
  Wand,
} from "lucide-react";
import { type ReactNode } from "react";

import { useDwTables } from "../api/dwModel";
import {
  useLayerApprovals,
  useRecalculateScore,
  useScore,
  useScoreGates,
  useScoreHistory,
  type FailedCheck,
} from "../api/score";
import { allows, type Workspace } from "../api/workspaces";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import {
  explainPrompt,
  failedCheckContext,
  fixPrompt,
  type AssistantRequest,
} from "./assistantRequests";
import {
  GRADE_VARIANTS,
  RunChecksButton,
  RunError,
  RunFailedStrip,
  SEVERITY_VARIANTS,
  Trend,
  dateTime,
  deltaText,
  gradeOf,
  plural,
} from "./checksParts";
import { FixImpacts } from "./FixImpacts";
import { EmptyState, ErrorText, h3Classes, monoClasses } from "./parts";
import type { MappingsTarget } from "./StagingChecksPanel";

type Layer = "core" | "mart";
type Severity = "error" | "warning" | "info";

/** What a failed object offers to fix it: a page it opens, Fix impacts, or the Assistant. */
type Fix =
  | { kind: "model"; label: string }
  | { kind: "mappings"; label: string }
  | { kind: "impacts" }
  | { kind: "propose" }
  /** No action but Explain: a check this page has no entry for. */
  | { kind: "none" };

const EDIT_MODEL: Fix = { kind: "model", label: "Edit in Model" };
const RENAME_MODEL: Fix = { kind: "model", label: "Rename in Model" };
const EDIT_MAPPINGS: Fix = { kind: "mappings", label: "Edit in Mappings" };
const REVIEW_MAPPINGS: Fix = { kind: "mappings", label: "Review in Mappings" };
const IMPACTS: Fix = { kind: "impacts" };
const PROPOSE: Fix = { kind: "propose" };
const NONE: Fix = { kind: "none" };

interface Check {
  code: string;
  category: string;
  title: string;
  hint: string;
  fix: Fix;
  /** Applies to one Layer only. */
  only?: Layer;
}

/** The checks Core and Mart are scored on, in the order they are listed (backend score_checks). */
const CHECKS: Check[] = [
  {
    code: "fact_has_grain",
    category: "Completeness",
    title: "Every fact has a grain statement",
    hint: "Write what one row of the fact means in its grain statement.",
    fix: EDIT_MODEL,
  },
  {
    code: "column_covered",
    category: "Completeness",
    title: "Every column is covered in every branch",
    hint: "Map the column in each branch, or mark it not available in that branch.",
    fix: EDIT_MAPPINGS,
  },
  {
    code: "aggregate_group_by",
    category: "Completeness",
    title: "Aggregate tables group by every non-aggregated column",
    hint: "Add the column to the table rule's GROUP BY, or aggregate it.",
    fix: EDIT_MAPPINGS,
  },
  {
    code: "dimension_has_keys",
    category: "Dimensional modeling",
    title: "Every dimension has a surrogate key and a natural key",
    hint: "Give the dimension an integer surrogate key and mark its business key as the natural key.",
    fix: EDIT_MODEL,
  },
  {
    code: "fact_has_dimension_fk",
    category: "Dimensional modeling",
    title: "Every fact has at least one dimension foreign key",
    hint: "The fact needs a key column to a dimension and a lookup that fills it.",
    fix: PROPOSE,
  },
  {
    code: "no_fact_to_fact_fk",
    category: "Dimensional modeling",
    title: "No fact-to-fact foreign keys",
    hint: "Point the key at a shared dimension instead of another fact.",
    fix: PROPOSE,
  },
  {
    code: "time_fact_has_date_dimension",
    category: "Dimensional modeling",
    title: "Facts with time-based measures link to a date dimension",
    hint: "The fact needs a date key to the date dimension and a lookup that fills it.",
    fix: PROPOSE,
  },
  {
    code: "measure_has_additivity",
    category: "Dimensional modeling",
    title: "Every measure declares additivity",
    hint: "Set the measure's additivity: additive, semi-additive or non-additive.",
    fix: EDIT_MODEL,
  },
  {
    code: "dimension_has_scd_type",
    category: "Dimensional modeling",
    title: "Every dimension declares an SCD type",
    hint: "Choose SCD type 1 or 2 for the dimension.",
    fix: EDIT_MODEL,
  },
  {
    code: "no_deep_snowflake",
    category: "Dimensional modeling",
    title: "No snowflaking deeper than one level",
    hint: "Fold the outer dimension's attributes into the one the fact references.",
    fix: PROPOSE,
  },
  {
    code: "fact_fk_is_lookup",
    category: "Dimensional modeling",
    title: "Every Core fact foreign key is mapped as a lookup",
    hint: "Map the key as a lookup into its dimension.",
    fix: EDIT_MAPPINGS,
    only: "core",
  },
  {
    code: "bridge_has_keys",
    category: "Dimensional modeling",
    title: "Every bridge table has a group key and two foreign keys",
    hint: "Give the bridge a group key and keys to both sides.",
    fix: PROPOSE,
  },
  {
    code: "naming_conventions",
    category: "Consistency",
    title: "Naming conventions respected",
    hint: "Rename: fact_ or dim_ prefix, lower case, within the platform's limit.",
    fix: RENAME_MODEL,
  },
  {
    code: "same_name_same_type",
    category: "Consistency",
    title: "Same-named columns share the same data type",
    hint: "Give every column of this name the same type.",
    fix: EDIT_MODEL,
  },
  {
    code: "inputs_from_layer_below",
    category: "Consistency",
    title: "Inputs come only from the Layer below",
    hint: "Read from the Layer below only: Core reads Staging, Mart reads Core.",
    fix: EDIT_MAPPINGS,
  },
  {
    code: "conformed_dimension_shared",
    category: "Consistency",
    title: "Conformed dimensions are used by at least two facts",
    hint: "Reuse the shared dimension in the facts that describe the same thing.",
    fix: PROPOSE,
  },
  {
    code: "mapping_parses",
    category: "Traceability",
    title: "Every mapping expression, join and filter parses",
    hint: "Correct the SQL of the mapping.",
    fix: EDIT_MAPPINGS,
  },
  {
    code: "inputs_exist",
    category: "Traceability",
    title: "All mapped input columns exist",
    hint: "Point the mapping at a column that exists in the Layer below.",
    fix: EDIT_MAPPINGS,
  },
  {
    code: "no_source_removed_inputs",
    category: "Traceability",
    title: "No mapping reads a column removed from the source",
    hint: "Remap or drop what reads the removed column.",
    fix: IMPACTS,
  },
  {
    code: "table_has_description",
    category: "Documentation",
    title: "Every DW table has a description",
    hint: "Add a business description.",
    fix: EDIT_MODEL,
  },
  {
    code: "measure_has_description",
    category: "Documentation",
    title: "Every measure has a description",
    hint: "Add a business description.",
    fix: EDIT_MODEL,
  },
  {
    code: "surrogate_key_integer",
    category: "Performance readiness",
    title: "Surrogate keys use integer types",
    hint: "Use an integer type for the surrogate key (the YYYYMMDD date key qualifies).",
    fix: EDIT_MODEL,
  },
  {
    code: "fact_no_free_text",
    category: "Performance readiness",
    title: "No free-text columns on fact tables",
    hint: "Move the text to a dimension, or keep it as a degenerate dimension.",
    fix: PROPOSE,
  },
  {
    code: "fact_width",
    category: "Performance readiness",
    title: "Fact tables are no wider than 60 columns",
    hint: "Split the fact, or move descriptive columns to dimensions.",
    fix: PROPOSE,
  },
  {
    code: "pii_in_mart",
    category: "Privacy",
    title: "PII-derived columns reaching the Mart are flagged",
    hint: "Check the Mart needs this column; hash or drop it if not.",
    fix: REVIEW_MAPPINGS,
    only: "mart",
  },
];

const LAYER_NAMES: Record<Layer, string> = { core: "Core", mart: "Mart" };

const SEVERITY_ORDER: Record<Severity, number> = {
  error: 0,
  warning: 1,
  info: 2,
};

const SEVERITY_ICONS: Record<Severity, string> = {
  error: "text-danger",
  warning: "text-warning",
  info: "text-subtle-foreground",
};

const countLabel = (n: number, severity: Severity) =>
  severity === "info" ? `${n} info` : plural(n, severity, `${severity}s`);

const capitalise = (text: string) =>
  text.charAt(0).toUpperCase() + text.slice(1);

/** A check the backend reports that this page has no entry for: its own title and hint. */
function unknownCheck(item: FailedCheck): Check {
  return {
    code: item.check_code,
    category: item.category,
    title: item.title,
    hint: item.fix_hint,
    fix: NONE,
  };
}

/** The table an object's link points at (the link is `?table=<id>[&column=<id>]`). */
function linkedTable(item: FailedCheck): string {
  return (
    new URLSearchParams(item.link.replace(/^[^?]*\?/, "")).get("table") ??
    item.table_id
  );
}

const rowClasses = "grid items-center gap-x-3 gap-y-1 px-4 py-3";

/**
 * The Core or Mart Layer's Checks page: its rule-based score, the approval line, the trend and
 * the checks it is scored on. Each failing check lists the objects at fault, with Explain and
 * either the button that opens Model or Mappings ready to fix it or, for a design change,
 * Propose fix. Run checks scores again (owners and editors).
 */
export function LayerChecksPanel({
  workspace,
  layer,
  onOpenModel,
  onOpenMappings,
  onAsk,
}: {
  workspace: Workspace;
  layer: Layer;
  /** Opens the Layer's Model page: with a table, and its Edit dialog or one column's. */
  onOpenModel: (tableId?: string, open?: MappingsTarget) => void;
  /** Opens the Layer's Mappings page: with a table, and a column selected. */
  onOpenMappings: (tableId?: string, open?: MappingsTarget) => void;
  /** Asks the assistant about a failed check. */
  onAsk: (request: Omit<AssistantRequest, "nonce">) => void;
}) {
  const name = LAYER_NAMES[layer];
  const score = useScore(workspace.id);
  const history = useScoreHistory(workspace.id);
  const gates = useScoreGates(workspace.id);
  const approvals = useLayerApprovals(workspace.id);
  const tables = useDwTables(workspace.id, layer);
  const run = useRecalculateScore(workspace.id);
  const active = workspace.status !== "archived";
  const canRun = allows(workspace, "dw_schema.edit") && active;
  const canEdit = canRun;
  const canAsk = allows(workspace, "assistant.ask") && active;
  const canReview = allows(workspace, "change_set.review") && active;
  const canPropose = canAsk && canReview;

  const header = (
    grade?: keyof typeof GRADE_VARIANTS | null,
    facts?: ReactNode,
    description?: string,
    showRun = Boolean(facts),
  ) => (
    <header className="flex flex-col gap-2 border-b border-border pb-5">
      <div className="flex flex-wrap items-center justify-between gap-x-4 gap-y-2">
        <h3
          id="folder-title"
          className={cn(
            h3Classes,
            "flex flex-wrap items-center gap-x-2 gap-y-1",
          )}
        >
          {name} checks
          {grade && (
            <Badge variant={GRADE_VARIANTS[grade]}>Grade {grade}</Badge>
          )}
        </h3>
        {showRun && canRun && <RunChecksButton run={run} layerName={name} />}
      </div>
      {description && (
        <p className="max-w-prose text-sm text-muted-foreground">
          {description}
        </p>
      )}
      {facts && (
        <p className="text-sm text-muted-foreground tabular-nums">{facts}</p>
      )}
      <RunError run={run} />
    </header>
  );

  if (
    score.isPending ||
    (!score.isError &&
      (history.isPending || gates.isPending || approvals.isPending))
  ) {
    return <Loading />;
  }
  const checks = CHECKS.filter((c) => !c.only || c.only === layer);
  const disabledCodes = new Set(
    (score.data?.disabled_checks ?? []).map((d) => d.check_code),
  );
  const applicable = checks.filter((c) => !disabledCodes.has(c.code));
  const description = `${name} is scored by ${applicable.length} fixed rules, not by AI. The score counts toward the Data Warehouse score and decides whether the Layer can be approved.`;

  if (score.isError) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-5">
        {header(null, null, description, true)}
        <ErrorText>Could not load the score: {score.error.message}</ErrorText>
      </section>
    );
  }
  const scored = score.data.layers.find((l) => l.layer === layer);
  if (!scored?.scored || scored.score == null) {
    return (
      <section aria-labelledby="folder-title" className="flex flex-col gap-5">
        {header(null, null, description)}
        <EmptyState title="Not scored">
          {name} has no tables yet.{" "}
          {layer === "core"
            ? "Generate the Core Layer on Model"
            : "Generate the Mart Layer on Model once Core has an accepted fact"}
          ; it is scored as soon as it has tables.
          <span className="mt-3 block">
            <Button type="button" onClick={() => onOpenModel()}>
              Open Model
              <ArrowRight aria-hidden />
            </Button>
          </span>
        </EmptyState>
      </section>
    );
  }

  const value = scored.score;
  const grade = scored.grade ?? gradeOf(value);
  const failed = score.data.failed_checks.filter((c) => c.layer === layer);
  const errors = failed.filter((c) => c.severity === "error").length;
  const capped = errors > 0 && grade !== gradeOf(value);
  const runs = (history.data ?? []).flatMap((r) => {
    const s = r.layers.find((l) => l.layer === layer)?.score;
    return s == null ? [] : [s];
  });
  const previous = runs.length > 1 ? runs[runs.length - 2] : undefined;
  const delta = previous === undefined ? null : Math.round(value - previous);
  const columnCount = tables.data?.reduce((n, t) => n + t.column_count, 0);
  const failedAt = score.data.last_failure_at;

  // The approval line: why the Layer can't be approved, or that it can (or already is).
  const gate = gates.data?.find((g) => g.layer === layer);
  const minimum = gate?.configured ? gate.min_score : undefined;
  const statusOf = (l: Layer) =>
    approvals.data?.find((a) => a.layer === l)?.status;
  const reasons: string[] = [];
  if (errors > 0) {
    reasons.push(`${plural(errors, "error", "errors")} to fix`);
  }
  if (minimum !== undefined && value < minimum) {
    reasons.push(`under the minimum of ${minimum}`);
  }
  const coreStatus = statusOf("core");
  if (
    layer === "mart" &&
    coreStatus !== undefined &&
    coreStatus !== "approved"
  ) {
    reasons.push("Core isn't approved yet");
  }
  const approval =
    statusOf(layer) === "approved" ? (
      <>
        <Badge variant="success" dot>
          Approved
        </Badge>
        <span>This Layer is approved.</span>
      </>
    ) : reasons.length > 0 ? (
      <>
        <Badge variant="danger" dot>
          Can&apos;t be approved
        </Badge>
        <span>{capitalise(reasons.join(", "))}</span>
      </>
    ) : (
      <>
        <Badge variant="success" dot>
          Ready to approve
        </Badge>
        <span>
          {minimum !== undefined
            ? `No errors, above the minimum of ${minimum}`
            : "No errors"}
        </span>
      </>
    );

  // Failing checks first, errors then warnings then info; a stable sort keeps the list's order.
  const byCode = new Map<string, FailedCheck[]>();
  for (const item of failed) {
    byCode.set(item.check_code, [...(byCode.get(item.check_code) ?? []), item]);
  }
  const known = new Set(checks.map((c) => c.code));
  const failing = [
    ...applicable.filter((c) => byCode.has(c.code)),
    ...[...byCode.entries()]
      .filter(([code]) => !known.has(code))
      .map(([, items]) => unknownCheck(items[0]!)),
  ].sort(
    (a, b) =>
      SEVERITY_ORDER[byCode.get(a.code)![0]!.severity] -
      SEVERITY_ORDER[byCode.get(b.code)![0]!.severity],
  );
  const passing = applicable.filter((c) => !byCode.has(c.code));
  const disabled = score.data.disabled_checks.filter((d) =>
    checks.some((c) => c.code === d.check_code),
  );
  const total = applicable.length;

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-6">
      {header(
        grade,
        <>
          {plural(scored.table_count, "table", "tables")}
          {columnCount !== undefined &&
            ` · ${plural(columnCount, "column", "columns")}`}{" "}
          ·{" "}
          <span className="inline-flex items-center gap-1.5">
            <i
              aria-hidden
              className={cn(
                "size-1.5 rounded-full",
                failedAt ? "bg-danger" : "bg-success",
              )}
            />
            Scored {dateTime(score.data.calculated_at)}
            {failedAt ? "" : ", updates after every change"}
          </span>
        </>,
        description,
      )}

      {failedAt && (
        <RunFailedStrip
          failedAt={failedAt}
          scoredAt={score.data.calculated_at}
        />
      )}

      <section
        aria-labelledby="score-title"
        className="grid items-center gap-x-8 gap-y-4 rounded-pill border border-border bg-surface-raised p-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1.4fr)]"
      >
        <div className="flex min-w-0 flex-col gap-2">
          <span
            id="score-title"
            className="flex items-center gap-2 text-sm font-medium text-muted-foreground [&_svg]:size-4 [&_svg]:text-subtle-foreground"
          >
            <Gauge aria-hidden />
            Checks score
          </span>
          <span className="flex items-baseline gap-2 text-3xl font-semibold tabular-nums">
            {Math.round(value)}
            <small className="text-sm font-normal text-muted-foreground">
              / 100
            </small>
          </span>
          <p className="text-sm text-muted-foreground">
            {capped ? (
              <>
                <b className="font-medium text-foreground">Capped at grade C</b>{" "}
                while {errors} {errors === 1 ? "error is" : "errors are"}{" "}
                unresolved.
              </>
            ) : delta === null ? null : (
              `${deltaText(delta)} since the last run.`
            )}
          </p>
          <p
            aria-label="Approval"
            className="flex flex-wrap items-center gap-x-2 gap-y-1 text-sm text-muted-foreground"
          >
            {approval}
          </p>
        </div>
        <Trend runs={runs} name={`${name} checks score`} minimum={minimum} />
      </section>

      <section aria-labelledby="checks-title" className="flex flex-col gap-3">
        <div className="flex flex-col gap-1">
          <h4
            id="checks-title"
            className="text-xs font-medium tracking-wide text-subtle-foreground uppercase"
          >
            Results
          </h4>
          <p className="text-sm text-muted-foreground tabular-nums">
            {failing.length > 0
              ? `${failing.length} of ${total} checks fail. Fix errors first: they hold the grade at C and block approval.`
              : `All ${total} checks pass.`}
          </p>
        </div>
        <div className="flex flex-col overflow-hidden rounded-pill border border-border bg-surface-raised">
          {failing.map((check) => (
            <FailingRow
              key={check.code}
              check={check}
              items={byCode.get(check.code) ?? []}
              layer={layer}
              workspace={workspace}
              canEdit={canEdit}
              canAsk={canAsk}
              canPropose={canPropose}
              canImpacts={canReview}
              onOpenModel={onOpenModel}
              onOpenMappings={onOpenMappings}
              onAsk={onAsk}
            />
          ))}
          {passing.length + disabled.length > 0 && (
            <details
              aria-label={plural(passing.length, "check passes", "checks pass")}
              className="group border-b border-border last:border-b-0"
            >
              <summary
                className={cn(
                  rowClasses,
                  "cursor-pointer list-none grid-cols-[1.25rem_minmax(0,1fr)_1rem] hover:bg-surface sm:grid-cols-[1.25rem_minmax(0,1fr)_auto_1rem] [&::-webkit-details-marker]:hidden",
                )}
              >
                <CircleCheck aria-hidden className="size-4 text-success" />
                <span className="font-medium">
                  {plural(passing.length, "check passes", "checks pass")}
                </span>
                <span className="col-start-2 text-sm text-muted-foreground sm:col-start-auto">
                  {disabled.length > 0 ? `${disabled.length} disabled` : ""}
                </span>
                <ChevronDown
                  aria-hidden
                  className="size-4 text-subtle-foreground transition-transform duration-120 group-open:rotate-180"
                />
              </summary>
              <ul className="border-t border-border bg-surface">
                {passing.map((c) => (
                  <li
                    key={c.code}
                    className="flex items-center gap-3 border-b border-border py-2.5 ps-4 pe-4 text-sm last:border-b-0"
                  >
                    <CircleCheck
                      aria-hidden
                      className="size-4 shrink-0 text-success"
                    />
                    <span className="min-w-0 flex-1">{c.title}</span>
                    <span className="text-xs text-subtle-foreground">
                      {c.category}
                    </span>
                  </li>
                ))}
                {disabled.map((d) => (
                  <li
                    key={d.check_code}
                    className="grid grid-cols-[1rem_minmax(0,1fr)_auto] items-center gap-x-3 gap-y-1 border-b border-border py-2.5 ps-4 pe-4 text-sm last:border-b-0"
                  >
                    <CircleMinus
                      aria-hidden
                      className="size-4 text-subtle-foreground"
                    />
                    <span className="flex min-w-0 flex-wrap items-center gap-2">
                      {d.title}
                      <Badge>Disabled</Badge>
                    </span>
                    <span className="text-xs text-subtle-foreground">
                      {d.category}
                    </span>
                    <span className="col-start-2 text-muted-foreground [overflow-wrap:anywhere]">
                      {d.reason}
                      {d.disabled_by ? ` ${d.disabled_by}, ` : " "}
                      {new Date(d.disabled_at).toLocaleDateString("en-GB", {
                        day: "numeric",
                        month: "short",
                        year: "numeric",
                      })}
                      .
                    </span>
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      </section>
    </section>
  );
}

function FailingRow({
  check,
  items,
  layer,
  workspace,
  canEdit,
  canAsk,
  canPropose,
  canImpacts,
  onOpenModel,
  onOpenMappings,
  onAsk,
}: {
  check: Check;
  items: FailedCheck[];
  layer: Layer;
  workspace: Workspace;
  canEdit: boolean;
  canAsk: boolean;
  canPropose: boolean;
  canImpacts: boolean;
  onOpenModel: (tableId?: string, open?: MappingsTarget) => void;
  onOpenMappings: (tableId?: string, open?: MappingsTarget) => void;
  onAsk: (request: Omit<AssistantRequest, "nonce">) => void;
}) {
  const severity = (items[0]?.severity ?? "warning") as Severity;
  const fix = check.fix;
  const ask = (item: FailedCheck, prompt: string) =>
    onAsk({ prompt, context: failedCheckContext(item) });

  /** A table's own edit dialog, or one column's. */
  const target = (item: FailedCheck): MappingsTarget =>
    item.object_type === "column"
      ? { column: item.object_id }
      : { rename: true };

  return (
    <details
      open
      aria-label={check.title}
      className="group border-b border-border last:border-b-0"
    >
      <summary
        className={cn(
          rowClasses,
          "cursor-pointer list-none grid-cols-[1.25rem_minmax(0,1fr)_1rem] hover:bg-surface sm:grid-cols-[1.25rem_minmax(0,1fr)_auto_1rem] [&::-webkit-details-marker]:hidden",
        )}
      >
        <CircleX
          aria-hidden
          className={cn("size-4", SEVERITY_ICONS[severity])}
        />
        <span className="flex min-w-0 flex-col gap-0.5">
          <span className="text-xs text-subtle-foreground">
            {check.category}
          </span>
          <span className="font-medium">{check.title}</span>
        </span>
        <span className="col-start-2 sm:col-start-auto">
          <Badge variant={SEVERITY_VARIANTS[severity]} dot>
            {countLabel(items.length, severity)}
          </Badge>
        </span>
        <ChevronDown
          aria-hidden
          className="size-4 text-subtle-foreground transition-transform duration-120 group-open:rotate-180"
        />
      </summary>
      <div className="border-t border-border bg-surface">
        <p className="py-2.5 ps-4 pe-4 text-sm text-muted-foreground sm:ps-12">
          {check.hint}
          {fix.kind === "propose" &&
            " This needs a design change: Propose fix asks the Assistant to draft it."}
        </p>
        <ul>
          {items.map((item, index) => {
            const tableId = linkedTable(item);
            return (
              <li
                key={`${item.object_id}:${index}`}
                className="grid grid-cols-1 items-start gap-x-4 gap-y-1 border-t border-border bg-surface-raised py-2.5 ps-4 pe-4 sm:grid-cols-[minmax(0,1fr)_auto] sm:ps-12"
              >
                <a
                  href={`?${new URLSearchParams({ folder: `dw/${layer}/model`, table: tableId })}`}
                  title={`Opens it on ${LAYER_NAMES[layer]} Model`}
                  onClick={(event) => {
                    event.preventDefault();
                    onOpenModel(tableId);
                  }}
                  className={cn(
                    monoClasses,
                    "w-fit break-all text-foreground underline decoration-border-strong underline-offset-4 hover:text-primary hover:decoration-primary",
                  )}
                >
                  {item.object_name}
                </a>
                <span className="flex flex-wrap items-center gap-1 sm:row-span-2 sm:col-start-2 sm:row-start-1 sm:justify-end">
                  {canAsk && (
                    <Button
                      type="button"
                      size="sm"
                      title="Asks the Assistant why this check failed"
                      onClick={() => ask(item, explainPrompt(item))}
                    >
                      <MessageCircle aria-hidden />
                      Explain
                    </Button>
                  )}
                  {fix.kind === "propose" && canPropose && (
                    <Button
                      type="button"
                      size="sm"
                      title="Asks the Assistant for a Change Set that fixes it"
                      onClick={() => ask(item, fixPrompt(item))}
                    >
                      <Wand aria-hidden />
                      Propose fix
                    </Button>
                  )}
                  {fix.kind === "impacts" && canImpacts && (
                    <FixImpacts workspace={workspace} />
                  )}
                  {(fix.kind === "model" || fix.kind === "mappings") &&
                    canEdit && (
                      <Button
                        type="button"
                        size="sm"
                        title={`Opens ${LAYER_NAMES[layer]} ${fix.kind === "model" ? "Model" : "Mappings"} with this ready to fix`}
                        onClick={() =>
                          fix.kind === "model"
                            ? onOpenModel(tableId, target(item))
                            : onOpenMappings(
                                tableId,
                                item.object_type === "column"
                                  ? { column: item.object_id }
                                  : undefined,
                              )
                        }
                      >
                        <Pencil aria-hidden />
                        {fix.label}
                      </Button>
                    )}
                </span>
                <span className="text-sm [overflow-wrap:anywhere] text-muted-foreground">
                  {item.message}
                </span>
              </li>
            );
          })}
        </ul>
      </div>
    </details>
  );
}
