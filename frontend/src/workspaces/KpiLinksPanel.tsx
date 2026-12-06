"use client";

import { Link2 } from "lucide-react";
import { useMemo, useState } from "react";

import { ApiError } from "../api/client";
import type { LinkSuggestion } from "../api/kpiAutoLink";
import { useLinkableColumns, useSetKpiLinks, type Kpi, type KpiLink } from "../api/kpis";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Checkbox } from "../components/ui/checkbox";
import { Input } from "../components/ui/input";
import { Label } from "../components/ui/label";
import { toast } from "../components/ui/sonner";
import { Textarea } from "../components/ui/textarea";
import { Tooltip, TooltipContent, TooltipTrigger } from "../components/ui/tooltip";
import { cn } from "../lib/utils";
import { ErrorText, monoClasses } from "./parts";

const RELOAD_MESSAGE = "This KPI changed since you opened it. Reload and try again.";

/** `measure` or `dimension`: every column that is not a measure reads as a dimension column. */
export function RoleBadge({ role }: { role: string }) {
  return role === "measure" ? <Badge variant="accent">measure</Badge> : <Badge>dimension</Badge>;
}

const columnLabel = (link: Pick<KpiLink, "layer" | "table_name" | "column_name">) =>
  `${link.layer}.${link.table_name}.${link.column_name}`;

type Reason = "needs_redesign" | "not_in_sources";

export const REASON_LABELS: Record<Reason, string> = {
  needs_redesign: "Needs redesign",
  not_in_sources: "Not in sources",
};

/** Why the model can't compute a KPI: Needs redesign (warning) or Not in sources (danger). */
export function ReasonBadge({ reason }: { reason: Reason | null }) {
  return reason === "needs_redesign" ? (
    <Badge variant="warning">{REASON_LABELS.needs_redesign}</Badge>
  ) : (
    <Badge variant="danger">{REASON_LABELS.not_in_sources}</Badge>
  );
}

/** The reason in words: the Staging tables Core or Mart doesn't model, or what is missing. A
 * mark from before the reasons reads as Not in sources. */
export function ReasonText({
  reason,
  tables,
  note,
}: {
  reason: Reason | null;
  tables: readonly string[];
  note: string | null;
}) {
  if (reason === "needs_redesign") {
    return (
      <>
        {REASON_LABELS.needs_redesign}
        {tables.length > 0 ? (
          <>
            :{" "}
            {tables.map((t, i) => (
              <span key={t}>
                {i > 0 && ", "}
                <span className={cn(monoClasses, "text-xs")}>{t}</span>
              </span>
            ))}{" "}
            {tables.length === 1 ? "isn't" : "aren't"} modelled in Core or Mart
          </>
        ) : note ? (
          `: ${note}`
        ) : null}
        .
      </>
    );
  }
  return (
    <>
      {REASON_LABELS.not_in_sources}
      {note ? `: ${note}` : ""}.
    </>
  );
}

/** How a KPI stands with the model: it links a measure, is marked, or is not linked. The
 * server works it out (`link_status`), so the list and the side panel always agree. */
export function LinkStatusBadge({
  kpi,
  noModel = false,
}: {
  kpi: Pick<Kpi, "link_status"> & Partial<Pick<Kpi, "feasibility">>;
  /** Core and Mart have no tables yet: nothing can be linked, so there is no status. */
  noModel?: boolean;
}) {
  if (noModel) {
    return <span className="text-subtle-foreground">—</span>;
  }
  switch (kpi.link_status) {
    case "needs_redesign":
    case "not_in_sources":
      return <ReasonBadge reason={kpi.link_status} />;
    case "supported":
      // Linked, but a column it reads isn't mapped yet (the side panel passes the KPI whole).
      return kpi.feasibility === "needs_mapping" ? (
        <Badge variant="warning">Needs mapping</Badge>
      ) : (
        <Badge variant="success">Supported</Badge>
      );
    default:
      return <Badge variant="warning">Not linked</Badge>;
  }
}

/** The "Linked columns" section of a KPI's side panel: its columns, its mark, or neither. */
export function LinkedColumns({
  kpi,
  links,
  loading,
  error,
  noModel,
}: {
  kpi: Kpi;
  links: readonly KpiLink[];
  loading: boolean;
  error: Error | null;
  noModel: boolean;
}) {
  return (
    <section aria-label="Linked columns" className="flex flex-col gap-2">
      <h3 className="m-0 text-xs font-medium text-subtle-foreground">Linked columns</h3>
      {error ? (
        <ErrorText>Could not load the links: {error.message}</ErrorText>
      ) : loading ? (
        <span className="text-sm text-muted-foreground">Loading…</span>
      ) : links.length > 0 ? (
        <ul className="m-0 flex list-none flex-col gap-1.5 p-0">
          {links.map((link) => (
            <li key={link.dw_column_id} className="flex items-center gap-2">
              <span className={cn(monoClasses, "text-xs")}>{columnLabel(link)}</span>
              <RoleBadge role={link.role} />
            </li>
          ))}
        </ul>
      ) : kpi.not_computable ? (
        <p className="m-0 text-sm text-muted-foreground">
          <b className="font-medium text-foreground">Marked:</b>{" "}
          <ReasonText
            reason={kpi.not_computable_reason}
            tables={kpi.not_computable_tables}
            note={kpi.not_computable_note}
          />
        </p>
      ) : noModel ? (
        <p className="m-0 text-sm text-muted-foreground">Generate Core first to link this KPI.</p>
      ) : (
        <p className="m-0 text-sm text-muted-foreground">
          Not linked to the model. Link the columns it&apos;s computed from, so it can be traced and
          checked.
        </p>
      )}
      {!loading && !error && (
        <div>
          <LinkStatusBadge kpi={kpi} noModel={noModel} />
        </div>
      )}
    </section>
  );
}

/** Edit links mode: the body (tick box, picker and Formula SQL box) and the footer (count,
 * Cancel, Save). The links and the SQL save together. */
export function EditLinks({
  workspaceId,
  kpi,
  links: current,
  suggestion,
  onDone,
}: {
  workspaceId: string;
  kpi: Kpi;
  /** The columns the KPI links to now. */
  links: readonly KpiLink[];
  /** Auto-link's suggestion to start from instead; saving settles it. */
  suggestion?: LinkSuggestion;
  onDone: () => void;
}) {
  const columns = useLinkableColumns(workspaceId, true);
  const save = useSetKpiLinks(workspaceId, kpi.id);
  const links = suggestion ? suggestion.columns : current;
  const [marked, setMarked] = useState(
    suggestion ? suggestion.columns.length === 0 : kpi.not_computable,
  );
  const [reason, setReason] = useState<Reason | null>(
    (suggestion ? suggestion.cannot_compute_reason : kpi.not_computable_reason) ?? null,
  );
  const [note, setNote] = useState(
    (suggestion ? suggestion.cannot_compute_note : kpi.not_computable_note) ?? "",
  );
  const [selected, setSelected] = useState<ReadonlySet<string>>(
    () => new Set(links.map((link) => link.dw_column_id)),
  );
  const [query, setQuery] = useState("");
  const [sql, setSql] = useState(suggestion?.formula_sql ?? kpi.formula_sql ?? "");

  // Links the picker does not list (a system column, a Core column behind a Mart one) stay
  // on save unless unticked here.
  const hidden = useMemo(() => {
    const listed = new Set((columns.data ?? []).map((column) => column.dw_column_id));
    return links.filter((link) => !listed.has(link.dw_column_id));
  }, [columns.data, links]);

  const groups = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const byTable = new Map<string, KpiLink[]>();
    for (const column of columns.data ?? []) {
      if (needle && !columnLabel(column).toLowerCase().includes(needle)) {
        continue;
      }
      const table = `${column.layer}.${column.table_name}`;
      byTable.set(table, [...(byTable.get(table) ?? []), column]);
    }
    return [...byTable];
  }, [columns.data, query]);

  function toggle(id: string, on: boolean) {
    const next = new Set(selected);
    if (on) {
      next.add(id);
    } else {
      next.delete(id);
    }
    setSelected(next);
  }

  function onSave() {
    save.mutate(
      {
        version: kpi.version,
        dw_column_ids: marked ? [] : [...selected],
        not_computable: marked,
        not_computable_note: marked ? note.trim() || null : null,
        not_computable_reason: marked ? reason : null,
        // Sent only when changed: the KPI's own SQL stays otherwise.
        ...(!marked && sql.trim() !== (kpi.formula_sql ?? "").trim()
          ? { formula_sql: sql.trim() || null }
          : {}),
      },
      {
        onSuccess: () => {
          toast.success("Links saved.");
          onDone();
        },
      },
    );
  }

  const conflict = save.error instanceof ApiError && save.error.code === "version_conflict";
  const count = marked
    ? "Marked: can't compute yet"
    : `${selected.size} ${selected.size === 1 ? "column" : "columns"} selected`;

  return (
    <>
      <div className="flex flex-1 flex-col gap-4 overflow-y-auto px-5 py-4">
        {suggestion && (
          <p className="m-0 text-sm text-muted-foreground">
            Pre-filled from the suggestion. Saving settles it.
          </p>
        )}
        {suggestion?.sql_fix_needed && (
          <p className="m-0 rounded-md bg-warning-subtle px-2.5 py-2 text-sm text-warning-strong">
            The current Formula SQL reads the old columns. Update it to read the new links before
            you save.
          </p>
        )}
        <div className="flex items-center gap-2">
          <Checkbox
            id="kpi-not-computable"
            checked={marked}
            onCheckedChange={(checked) => setMarked(checked === true)}
          />
          <Label htmlFor="kpi-not-computable" className="text-sm font-normal">
            The model can&apos;t compute this KPI yet
          </Label>
        </div>
        {marked && (
          <>
            <fieldset className="m-0 flex min-w-0 flex-col gap-2 border-0 p-0">
              <legend className="mb-1 p-0 text-xs text-subtle-foreground">Why it can&apos;t</legend>
              {(
                [
                  ["needs_redesign", "The data is in a Source System; Core or Mart needs a redesign"],
                  ["not_in_sources", "No Source System has this data"],
                ] as const
              ).map(([value, text]) => (
                <label key={value} className="flex items-center gap-2 text-sm">
                  <input
                    type="radio"
                    name="kpi-not-computable-reason"
                    className="size-4 accent-primary"
                    checked={reason === value}
                    onChange={() => setReason(value)}
                  />
                  {text}
                </label>
              ))}
            </fieldset>
            <Input
              aria-label="What's missing"
              placeholder="What's missing, e.g. complaint data from CRM"
              maxLength={1000}
              value={note}
              onChange={(event) => setNote(event.target.value)}
            />
          </>
        )}
        <fieldset disabled={marked} className="m-0 flex min-w-0 flex-col gap-3 border-0 p-0">
          <legend className="mb-2 p-0 text-xs text-subtle-foreground">
            Measures first, then dimension columns. Link Mart when it holds the measure and the
            KPI's breakdowns, otherwise Core.
          </legend>
          <Input
            type="search"
            aria-label="Search tables and columns"
            placeholder="Search tables and columns"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
          />
          {columns.isError ? (
            <ErrorText>Could not load the columns: {columns.error.message}</ErrorText>
          ) : columns.isLoading ? (
            <span className="text-sm text-muted-foreground">Loading…</span>
          ) : groups.length === 0 ? (
            <p className="m-0 text-sm text-muted-foreground">No columns to link.</p>
          ) : (
            <div className="flex flex-col gap-3">
              {groups.map(([table, items]) => (
                <div key={table} className="flex flex-col gap-1">
                  <h4 className={cn(monoClasses, "m-0 text-xs font-medium text-subtle-foreground")}>
                    {table}
                  </h4>
                  {items.map((column) => (
                    <label
                      key={column.dw_column_id}
                      className="flex items-center gap-2 rounded-md px-1 py-1 text-sm hover:bg-muted"
                    >
                      <Checkbox
                        aria-label={columnLabel(column)}
                        checked={selected.has(column.dw_column_id)}
                        onCheckedChange={(checked) => toggle(column.dw_column_id, checked === true)}
                      />
                      <span className={cn(monoClasses, "text-xs")}>{column.column_name}</span>
                      <RoleBadge role={column.role} />
                    </label>
                  ))}
                </div>
              ))}
            </div>
          )}
          {hidden.length > 0 && !query.trim() && (
            <div className="flex flex-col gap-1">
              <h4 className="m-0 text-xs font-medium text-subtle-foreground">
                Other linked columns
              </h4>
              {hidden.map((column) => (
                <label
                  key={column.dw_column_id}
                  className="flex items-center gap-2 rounded-md px-1 py-1 text-sm hover:bg-muted"
                >
                  <Checkbox
                    aria-label={columnLabel(column)}
                    checked={selected.has(column.dw_column_id)}
                    onCheckedChange={(checked) => toggle(column.dw_column_id, checked === true)}
                  />
                  <span className={cn(monoClasses, "text-xs")}>{columnLabel(column)}</span>
                  <RoleBadge role={column.role} />
                </label>
              ))}
            </div>
          )}
        </fieldset>
        {!marked && (
          <section className="flex flex-col gap-1.5">
            <Label htmlFor="kpi-formula-sql" className="text-xs font-medium text-subtle-foreground">
              Formula SQL
            </Label>
            <Textarea
              id="kpi-formula-sql"
              rows={7}
              spellCheck={false}
              className={cn(monoClasses, "resize-y text-xs")}
              value={sql}
              onChange={(event) => setSql(event.target.value)}
            />
            <p className="m-0 text-xs text-subtle-foreground">
              One SELECT on Core and Mart. It should read exactly the linked columns. When you save,
              DAWAM checks that it parses and that its columns exist.
            </p>
          </section>
        )}
        {save.error && <ErrorText>{conflict ? RELOAD_MESSAGE : save.error.message}</ErrorText>}
      </div>
      <footer className="flex items-center gap-2 border-t border-border px-5 py-3">
        <span className="mr-auto text-xs text-subtle-foreground">{count}</span>
        <Button type="button" variant="ghost" onClick={onDone}>
          Cancel
        </Button>
        <Button type="button" variant="primary" disabled={save.isPending || (marked && reason === null)}
          onClick={onSave}
        >
          {marked ? "Save" : "Save links and SQL"}
        </Button>
      </footer>
    </>
  );
}

export const NO_MODEL_TIP = "Generate Core first. There are no Core or Mart columns to link yet.";

/** The Edit links button; a reason (`tip`) disables it and shows as a tooltip. */
export function EditLinksButton({
  disabled = false,
  tip,
  onClick,
}: {
  disabled?: boolean;
  tip?: string;
  onClick: () => void;
}) {
  const button = (
    <Button type="button" disabled={disabled || tip != null} onClick={onClick}>
      <Link2 aria-hidden />
      Edit links
    </Button>
  );
  return tip ? (
    <Tooltip>
      <TooltipTrigger asChild>
        <span tabIndex={0}>{button}</span>
      </TooltipTrigger>
      <TooltipContent>{tip}</TooltipContent>
    </Tooltip>
  ) : (
    button
  );
}

/** The Edit KPI form's "Linked columns" row: a short summary and the Edit links button. */
export function LinksRow({
  kpi,
  changed,
  noModel,
  onEdit,
}: {
  kpi: Pick<Kpi, "link_count" | "not_computable">;
  /** The form has unsaved changes: opening the panel would lose them. */
  changed: boolean;
  noModel: boolean;
  onEdit: () => void;
}) {
  const summary = kpi.not_computable
    ? "Marked: the model can't compute this yet"
    : kpi.link_count > 0
      ? `${kpi.link_count} linked ${kpi.link_count === 1 ? "column" : "columns"}`
      : "Not linked";
  return (
    <div className="flex flex-col gap-1.5">
      <span className="text-sm font-medium">Linked columns</span>
      <div className="flex items-center gap-3">
        <span className="text-sm text-muted-foreground">{summary}</span>
        <EditLinksButton
          tip={noModel ? NO_MODEL_TIP : changed ? "Save or cancel your changes first" : undefined}
          onClick={onEdit}
        />
      </div>
    </div>
  );
}
