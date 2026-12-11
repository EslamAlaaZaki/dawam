"use client";

import { History } from "lucide-react";
import { useState } from "react";

import {
  useAudit,
  useAuditActors,
  type AuditAction,
  type AuditEntry,
  type AuditFilters,
} from "../api/audit";
import type { Workspace } from "../api/workspaces";
import { EmptyState } from "../components/EmptyState";
import { PageHeader } from "../components/PageHeader";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import { relativeTime } from "../lib/relativeTime";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import {
  ErrorText,
  NativeSelect,
  TableCard,
  labelClasses,
  monoClasses,
} from "./parts";

/** The Change type filter, in the prototype's order. */
const KINDS: [AuditAction, string][] = [
  ["add", "Add"],
  ["rename", "Rename"],
  ["edit", "Edit"],
  ["delete", "Delete"],
  ["upload", "Upload"],
  ["accept", "Accept AI suggestion"],
  ["reject", "Reject AI suggestion"],
  ["start", "Start job"],
  ["cancel", "Cancel job"],
];

/** What an entry's object is, as the Action column names it ("Edited DW column"). */
const OBJECTS: Record<string, string> = {
  source_system: "Source System",
  source_db_schema: "source schema",
  source_table: "source table",
  source_column: "source column",
  data_warehouse: "DW setup",
  dw_table: "DW table",
  dw_column: "DW column",
  dw_index: "index",
  table_mapping: "table mapping",
  column_mapping: "column mapping",
  mapping_branch: "mapping branch",
  kpi: "KPI",
  relationship: "relationship",
  file: "file",
};

/** Objects named by schema identifiers, shown in the mono face. */
const SCHEMA_OBJECTS = new Set([
  "source_system",
  "source_db_schema",
  "source_table",
  "source_column",
  "dw_table",
  "dw_column",
  "dw_index",
  "table_mapping",
  "column_mapping",
  "mapping_branch",
  "relationship",
  "catalog_suggestion",
  "pii_finding",
  "mapping_suggestion",
  "staging_source_change",
]);

/** Fields whose values are identifiers, types or SQL. */
const MONO_FIELDS = new Set([
  "name",
  "code",
  "data_type",
  "sql_expression",
  "formula_sql",
  "driving_input",
  "joins",
  "filters",
  "group_by",
  "having",
  "match_keys",
  "columns",
  "target_platform",
]);

const VERBS: Partial<Record<AuditAction, string>> = {
  add: "Added",
  rename: "Renamed",
  edit: "Edited",
  delete: "Deleted",
};

const FIXED: Partial<Record<AuditAction, string>> = {
  upload: "Uploaded file",
  accept: "Accepted AI suggestion",
  reject: "Rejected AI suggestion",
  start: "Started job",
  cancel: "Cancelled job",
};

/** How the change was made: the prototype's How tag. */
const HOW: Record<AuditEntry["via"], [string, "neutral" | "accent" | "info"]> =
  {
    user: ["By hand", "neutral"],
    ai: ["AI", "accent"],
    regeneration: ["AI", "accent"],
    propagation: ["Propagation", "info"],
    platform_change: ["Propagation", "info"],
    system_code_change: ["Propagation", "info"],
    sync: ["System", "neutral"],
    import: ["System", "neutral"],
    system: ["System", "neutral"],
  };

/** A whole object added or deleted lists this many fields, then how many more. */
const FIELDS_SHOWN = 3;

function actionLabel(entry: AuditEntry): string {
  const verb = VERBS[entry.action];
  if (verb) {
    return `${verb} ${OBJECTS[entry.entity_type] ?? entry.entity_type.replaceAll("_", " ")}`;
  }
  return FIXED[entry.action] ?? entry.action;
}

/** The line under the actor's name: how they came to make the change. */
function whoNotes(entry: AuditEntry): string[] {
  const notes: string[] = [];
  const job = entry.action === "start" || entry.action === "cancel";
  if (job && entry.actor_id && entry.via === "ai") notes.push("via Assistant");
  if (entry.action === "cancel" && entry.new?.cause === "workspace_archived") {
    notes.push("Archived the Workspace");
  }
  if (job && !entry.actor_id) notes.push("After an upload");
  if (entry.via === "propagation") notes.push("Applied downstream");
  if (entry.actor_former) notes.push("Former member");
  return notes;
}

function shown(value: unknown): string {
  if (value === null || value === undefined || value === "") return "—";
  if (typeof value === "string") return value;
  if (typeof value === "number" || typeof value === "boolean")
    return String(value);
  if (Array.isArray(value) && value.every((v) => typeof v !== "object")) {
    return value.length ? value.join(", ") : "—";
  }
  return JSON.stringify(value);
}

interface Field {
  name: string;
  old: string;
  new: string;
  mono: boolean;
}

function fields(entry: AuditEntry): Field[] {
  if (entry.action === "start" || entry.action === "cancel") return [];
  const old = entry.old ?? {};
  const now = entry.new ?? {};
  return [...new Set([...Object.keys(old), ...Object.keys(now)])]
    .map((key) => ({
      name: key.replaceAll("_", " "),
      old: shown(old[key]),
      new: shown(now[key]),
      mono: MONO_FIELDS.has(key) || key.startsWith("schemas."),
    }))
    .filter((field) => field.old !== "—" || field.new !== "—");
}

function at(iso: string): string {
  return new Date(iso).toLocaleString("en-GB", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

/** Midnight at the start of a `YYYY-MM-DD` day in the member's time zone, `days` later. */
function startOfDay(day: string, days = 0): string {
  const [year, month, date] = day.split("-").map(Number);
  return new Date(year!, month! - 1, date! + days).toISOString();
}

/** The last millisecond of a `YYYY-MM-DD` day in the member's time zone. */
function endOfDay(day: string): string {
  return new Date(new Date(startOfDay(day, 1)).getTime() - 1).toISOString();
}

/**
 * The Workspace's Audit page (owners only): every change to the design and every job
 * started or cancelled, newest first: who, when, how and what changed. Read-only.
 */
export function AuditPanel({ workspace }: { workspace: Workspace }) {
  const [kind, setKind] = useState("");
  const [who, setWho] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const filters: AuditFilters = {
    ...(kind && { action: kind as AuditAction }),
    ...(who && { actor: who }),
    ...(from && { since: startOfDay(from) }),
    // The whole of the "To" day: `until` is inclusive, so stop just before the next midnight.
    ...(to && { until: endOfDay(to) }),
  };
  const entries = useAudit(workspace.id, filters);
  const actors = useAuditActors(workspace.id);
  const filtered = Boolean(kind || who || from || to);
  const rows = entries.data?.pages.flatMap((page) => page.items) ?? [];

  function clear() {
    setKind("");
    setWho("");
    setFrom("");
    setTo("");
  }

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-5">
      <PageHeader
        title={<span id="folder-title">Audit</span>}
        description="Every change to the design and every job started or cancelled: who, when, how, and what changed."
      />
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div
          role="group"
          aria-label="Filter the audit"
          className="flex flex-wrap items-end gap-3"
        >
          <label className={labelClasses}>
            Change type
            <NativeSelect
              className="min-w-56"
              value={kind}
              onChange={(event) => setKind(event.target.value)}
            >
              <option value="">All changes</option>
              {KINDS.map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </NativeSelect>
          </label>
          <label className={labelClasses}>
            Who
            <NativeSelect
              className="min-w-48"
              value={who}
              onChange={(event) => setWho(event.target.value)}
            >
              <option value="">Everyone</option>
              {(actors.data ?? []).map((actor) => (
                <option
                  key={actor.actor_id ?? "system"}
                  value={actor.actor_id ?? "system"}
                >
                  {actor.former ? `${actor.name} (former member)` : actor.name}
                </option>
              ))}
            </NativeSelect>
          </label>
          <label className={labelClasses}>
            From
            <Input
              type="date"
              value={from}
              onChange={(event) => setFrom(event.target.value)}
            />
          </label>
          <label className={labelClasses}>
            To
            <Input
              type="date"
              value={to}
              onChange={(event) => setTo(event.target.value)}
            />
          </label>
          {filtered && (
            <Button type="button" variant="ghost" onClick={clear}>
              Clear filters
            </Button>
          )}
        </div>
        <p className="text-xs text-subtle-foreground">
          {filtered && entries.data
            ? `${rows.length} ${rows.length === 1 ? "entry" : "entries"} · newest first`
            : "Newest first"}
        </p>
      </div>
      {entries.isPending ? (
        <Loading className="p-0" />
      ) : entries.isError ? (
        <ErrorText>Could not load the audit: {entries.error.message}</ErrorText>
      ) : rows.length === 0 ? (
        <EmptyState icon={<History />} title="No changes of this kind yet">
          When someone makes one, it appears here.
        </EmptyState>
      ) : (
        <>
          <TableCard>
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead scope="col" className="w-1/8">
                    When
                  </TableHead>
                  <TableHead scope="col" className="w-1/6">
                    Who
                  </TableHead>
                  <TableHead scope="col" className="w-1/5">
                    Action
                  </TableHead>
                  <TableHead scope="col" className="w-1/5">
                    Object
                  </TableHead>
                  <TableHead scope="col" className="w-3/10">
                    Change
                  </TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {rows.map((entry) => (
                  <AuditRow key={entry.id} entry={entry} />
                ))}
              </TableBody>
            </Table>
          </TableCard>
          {entries.hasNextPage && !entries.isPlaceholderData && (
            <Button
              type="button"
              className="self-center"
              onClick={() => void entries.fetchNextPage()}
              disabled={entries.isFetchingNextPage}
            >
              Load more
            </Button>
          )}
        </>
      )}
    </section>
  );
}

function AuditRow({ entry }: { entry: AuditEntry }) {
  // Accepting or rejecting an AI suggestion is the AI's change, whatever its stored via.
  const suggestion = entry.action === "accept" || entry.action === "reject";
  const [how, howVariant] = suggestion ? HOW.ai : HOW[entry.via];
  const notes = whoNotes(entry);
  const changes = fields(entry);
  const whole = entry.action === "add" || entry.action === "delete";
  const listedFields = whole ? changes.slice(0, FIELDS_SHOWN) : changes;
  const more = changes.length - listedFields.length;
  const action = actionLabel(entry);
  return (
    <TableRow aria-label={`${action}: ${entry.object_name ?? ""}`}>
      <TableCell className="align-top whitespace-normal">
        <div className="flex flex-col gap-0.5">
          <span>{relativeTime(entry.created_at)}</span>
          <span className="text-xs text-subtle-foreground tabular-nums">
            {at(entry.created_at)}
          </span>
        </div>
      </TableCell>
      <TableCell className="align-top whitespace-normal">
        <div className="flex flex-col gap-0.5">
          <span
            className={entry.actor_id ? undefined : "text-muted-foreground"}
          >
            {entry.actor_name ?? "System"}
          </span>
          {notes.length > 0 && (
            <span className="text-xs text-subtle-foreground">
              {notes.join(" · ")}
            </span>
          )}
        </div>
      </TableCell>
      <TableCell className="align-top whitespace-normal">
        <div className="flex flex-col items-start gap-1">
          <span className="font-medium">{action}</span>
          <Badge variant={howVariant}>{how}</Badge>
        </div>
      </TableCell>
      <TableCell
        className={cn(
          "align-top whitespace-normal",
          SCHEMA_OBJECTS.has(entry.entity_type) && `${monoClasses} break-all`,
        )}
      >
        {entry.object_name ?? "—"}
      </TableCell>
      <TableCell className="align-top whitespace-normal">
        {listedFields.length === 0 ? (
          <span className="text-subtle-foreground">—</span>
        ) : (
          <div className="flex flex-col gap-0.5">
            {listedFields.map((field) => (
              <div
                key={field.name}
                className="flex flex-wrap items-baseline gap-1.5"
              >
                <span className="text-xs text-subtle-foreground">
                  {field.name}
                </span>
                <s
                  className={cn(
                    "text-subtle-foreground",
                    field.mono && monoClasses,
                  )}
                >
                  {field.old}
                </s>
                <span aria-hidden className="text-subtle-foreground">
                  →
                </span>
                <span className={cn(field.mono && monoClasses)}>
                  {field.new}
                </span>
              </div>
            ))}
            {more > 0 && (
              <span className="text-xs text-subtle-foreground">
                and {more} more {more === 1 ? "field" : "fields"}
              </span>
            )}
          </div>
        )}
      </TableCell>
    </TableRow>
  );
}
