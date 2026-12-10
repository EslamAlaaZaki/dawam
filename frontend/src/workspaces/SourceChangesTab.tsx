"use client";

import {
  Check,
  ChevronRight,
  CircleCheck,
  TriangleAlert,
  X,
} from "lucide-react";
import { useState, type ReactNode } from "react";

import {
  useDecideSourceChanges,
  useMarkSourceChangeRename,
  useSourceChangesImpact,
  type SourceChange,
  type SourceChangeKind,
} from "../api/sourceChanges";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Checkbox } from "../components/ui/checkbox";
import {
  Dialog,
  DialogClose,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "../components/ui/dialog";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "../components/ui/table";
import { cn } from "../lib/utils";
import { dateTime, plural } from "./checksParts";
import { ImpactList } from "./DeleteImpact";
import { Callout, ErrorText, monoClasses } from "./parts";

const KINDS: Record<
  SourceChangeKind,
  { label: string; variant: "success" | "danger" | "warning" | "info" }
> = {
  new_table: { label: "New table", variant: "success" },
  new_column: { label: "New column", variant: "success" },
  removed_table: { label: "Removed table", variant: "danger" },
  removed_column: { label: "Removed column", variant: "danger" },
  retyped: { label: "Type changed", variant: "warning" },
  now_nullable: { label: "Now nullable", variant: "warning" },
  now_not_null: { label: "Now NOT NULL", variant: "warning" },
  renamed: { label: "Renamed", variant: "info" },
};

const removal = (change: SourceChange) =>
  change.kind === "removed_table" || change.kind === "removed_column";

const isTable = (change: SourceChange) =>
  change.kind === "removed_table" || change.kind === "new_table";

/** The name a rename shows: a table's whole name, a column's name without its table. */
const renameName = (change: SourceChange) =>
  isTable(change)
    ? change.object_label
    : change.object_label.slice(change.object_label.lastIndexOf(".") + 1);

/**
 * The rows a Removed row may be renamed to: New columns of the same source table, or New
 * tables of the same Source System and schema.
 */
const renameTargets = (change: SourceChange, changes: SourceChange[]) => {
  if (change.kind === "removed_column") {
    return changes.filter(
      (c) =>
        c.kind === "new_column" &&
        c.source_system_id === change.source_system_id &&
        c.source_table_id === change.source_table_id,
    );
  }
  if (change.kind === "removed_table") {
    return changes.filter(
      (c) =>
        c.kind === "new_table" &&
        c.source_system_id === change.source_system_id &&
        c.source_schema === change.source_schema,
    );
  }
  return [];
};

/** Where the new object of a possible rename appeared. */
const appeared = (change: SourceChange) =>
  isTable(change)
    ? "A new table appeared in the same schema"
    : "A new column appeared in the same table";

type Outcome =
  | { kind: "accepted"; count: number }
  | { kind: "rejected"; count: number }
  | { kind: "renamed"; from: string; to: string; system: string };

/** The Mappings page's bulk bar, beside the tabs: Accept or Reject what is selected. */
export function SourceChangesBulkBar({
  selected,
  onAccept,
  onReject,
  pending,
}: {
  selected: number;
  onAccept: () => void;
  onReject: () => void;
  pending: boolean;
}) {
  if (selected === 0) {
    return null;
  }
  return (
    <div className="ms-auto flex flex-wrap items-center gap-2 pb-1.5 text-sm">
      <span className="text-muted-foreground tabular-nums">
        {selected} selected
      </span>
      <span aria-hidden className="text-subtle-foreground">
        ·
      </span>
      <Button type="button" size="sm" disabled={pending} onClick={onAccept}>
        <Check aria-hidden className="text-success-strong" />
        Accept selected
      </Button>
      <Button type="button" size="sm" disabled={pending} onClick={onReject}>
        <X aria-hidden className="text-danger-strong" />
        Reject selected
      </Button>
    </div>
  );
}

/** Accept and Reject, for one row or the selection, with the removal confirm and rename. */
export function useSourceChangeDecisions(
  workspaceId: string,
  changes: SourceChange[],
) {
  const accept = useDecideSourceChanges(workspaceId, "accept");
  const reject = useDecideSourceChanges(workspaceId, "reject");
  const rename = useMarkSourceChangeRename(workspaceId);
  const [selected, setSelected] = useState<Set<string>>(new Set());
  const [confirming, setConfirming] = useState<string[] | null>(null);
  const [renaming, setRenaming] = useState<SourceChange | null>(null);
  const [outcome, setOutcome] = useState<Outcome | null>(null);
  const forget = (ids: string[]) =>
    setSelected((s) => new Set([...s].filter((id) => !ids.includes(id))));

  const doAccept = (ids: string[]) => {
    setOutcome(null);
    accept.mutate(ids, {
      onSuccess: (count) => {
        forget(ids);
        setConfirming(null);
        setOutcome({ kind: "accepted", count });
      },
    });
  };
  return {
    selected,
    setSelected,
    confirming,
    setConfirming,
    renaming,
    setRenaming,
    outcome,
    setOutcome,
    accept,
    reject,
    rename,
    pending: accept.isPending || reject.isPending || rename.isPending,
    error: accept.error ?? reject.error ?? rename.error,
    /** Accept `ids`: a removal deletes, so it is confirmed first. */
    requestAccept: (ids: string[]) => {
      if (changes.some((c) => ids.includes(c.id) && removal(c))) {
        accept.reset();
        setConfirming(ids);
      } else {
        doAccept(ids);
      }
    },
    doAccept,
    doReject: (ids: string[]) => {
      setOutcome(null);
      reject.mutate(ids, {
        onSuccess: (count) => {
          forget(ids);
          setOutcome({ kind: "rejected", count });
        },
      });
    },
    doRename: (change: SourceChange, target: SourceChange) => {
      setOutcome(null);
      rename.mutate(
        { changeId: change.id, newChangeId: target.id },
        {
          onSuccess: () => {
            forget([change.id, target.id]);
            setRenaming(null);
            setConfirming(null);
            setOutcome({
              kind: "renamed",
              from: renameName(change),
              to: renameName(target),
              system: change.system_name,
            });
          },
        },
      );
    },
  };
}

export type SourceChangeDecisions = ReturnType<typeof useSourceChangeDecisions>;

/**
 * Staging > Mappings > Source changes (spec §6.7, stories 52a, 86, 86a): what each Source
 * System's latest Snapshot changed, one row per change. Nothing is applied until a row is
 * accepted, and Accept also applies what the change reaches in Core, Mart and the KPIs; a
 * row opens to show exactly what. A newer Snapshot replaces the rows still waiting.
 */
export function SourceChangesTab({
  workspaceId,
  changes,
  canDecide,
  decisions,
}: {
  workspaceId: string;
  changes: SourceChange[];
  canDecide: boolean;
  decisions: SourceChangeDecisions;
}) {
  const [open, setOpen] = useState<Set<string>>(new Set());
  const { selected, setSelected, outcome } = decisions;
  const groups: [string, [SourceChange, ...SourceChange[]]][] = [];
  for (const change of changes) {
    const group = groups.find(([id]) => id === change.source_system_id);
    if (group) {
      group[1].push(change);
    } else {
      groups.push([change.source_system_id, [change]]);
    }
  }
  const toggle = (set: Set<string>, id: string) => {
    const next = new Set(set);
    if (!next.delete(id)) {
      next.add(id);
    }
    return next;
  };
  const columns = canDecide ? 6 : 5;

  return (
    <div className="flex flex-col gap-4">
      {outcome && (
        <OutcomeStrip
          outcome={outcome}
          onDismiss={() => decisions.setOutcome(null)}
        />
      )}
      {decisions.error && !decisions.confirming && !decisions.renaming && (
        <ErrorText>{decisions.error.message}</ErrorText>
      )}
      <div className="overflow-hidden rounded-lg border border-border">
        <Table aria-label="Source changes">
          <TableHeader>
            <TableRow>
              {canDecide && (
                <TableHead className="w-8">
                  <Checkbox
                    aria-label="Select all changes"
                    checked={
                      selected.size === 0
                        ? false
                        : selected.size === changes.length
                          ? true
                          : "indeterminate"
                    }
                    onCheckedChange={(checked) =>
                      setSelected(
                        checked === true
                          ? new Set(changes.map((c) => c.id))
                          : new Set(),
                      )
                    }
                  />
                </TableHead>
              )}
              <TableHead className="w-32">Change</TableHead>
              <TableHead>Object</TableHead>
              <TableHead>Before → after</TableHead>
              <TableHead className="w-52">Reaches</TableHead>
              <TableHead className="w-48 text-right">Decision</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {groups.map(([systemId, rows]) => (
              <SystemGroup
                key={systemId}
                rows={rows}
                columns={columns}
                render={(change) => (
                  <ChangeRow
                    key={change.id}
                    workspaceId={workspaceId}
                    change={change}
                    changes={changes}
                    canDecide={canDecide}
                    decisions={decisions}
                    columns={columns}
                    selected={selected.has(change.id)}
                    onSelect={() => setSelected((s) => toggle(s, change.id))}
                    open={open.has(change.id)}
                    onToggle={() => setOpen((s) => toggle(s, change.id))}
                  />
                )}
              />
            ))}
          </TableBody>
        </Table>
        {changes.length === 0 && (
          <p className="m-0 px-4 py-6 text-sm text-muted-foreground">
            No source changes waiting. The next Snapshot lists what it changes
            here.
          </p>
        )}
      </div>
      <RemovalConfirm
        workspaceId={workspaceId}
        changes={changes}
        decisions={decisions}
      />
      <RenameDialog changes={changes} decisions={decisions} />
    </div>
  );
}

function SystemGroup({
  rows,
  columns,
  render,
}: {
  rows: [SourceChange, ...SourceChange[]];
  columns: number;
  render: (change: SourceChange) => ReactNode;
}) {
  const [first] = rows;
  return (
    <>
      <TableRow>
        <TableCell colSpan={columns} className="bg-surface">
          <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-sm">
            <span className="font-medium">{first.system_name}</span>
            <span className="text-muted-foreground">
              Snapshot {dateTime(first.snapshot_taken_at)}
            </span>
            <span className="ms-auto text-xs text-muted-foreground tabular-nums">
              {plural(rows.length, "change", "changes")}
            </span>
          </div>
        </TableCell>
      </TableRow>
      {rows.map(render)}
    </>
  );
}

/** "1 Core · 2 Mart · 1 KPI", or "Staging only" when nothing above Staging reads it. */
function reaches({ core, mart, kpi }: SourceChange["reaches"]) {
  const parts = [
    core > 0 && `${core} Core`,
    mart > 0 && `${mart} Mart`,
    kpi > 0 && plural(kpi, "KPI", "KPIs"),
  ].filter(Boolean);
  return parts.length > 0 ? parts.join(" · ") : "Staging only";
}

function ChangeRow({
  workspaceId,
  change,
  changes,
  canDecide,
  decisions,
  columns,
  selected,
  onSelect,
  open,
  onToggle,
}: {
  workspaceId: string;
  change: SourceChange;
  changes: SourceChange[];
  canDecide: boolean;
  decisions: SourceChangeDecisions;
  columns: number;
  selected: boolean;
  onSelect: () => void;
  open: boolean;
  onToggle: () => void;
}) {
  // The list counts what each row reaches; the exact impact is fetched when it opens.
  const impact = useSourceChangesImpact(workspaceId, [change.id], open);
  const kind = KINDS[change.kind];
  const renameable = canDecide && renameTargets(change, changes).length > 0;
  const panelId = `source-change-${change.id}`;
  return (
    <>
      <TableRow className={cn(selected && "bg-primary-subtle")}>
        {canDecide && (
          <TableCell className="w-8">
            <Checkbox
              aria-label="Select this change"
              checked={selected}
              onCheckedChange={onSelect}
            />
          </TableCell>
        )}
        <TableCell>
          <Badge variant={kind.variant}>{kind.label}</Badge>
        </TableCell>
        <TableCell>
          <div className="flex flex-col items-start gap-1">
            <span className={cn(monoClasses, "break-all")}>
              {change.object_label}
            </span>
            {renameable && (
              <span className="flex flex-wrap items-center gap-2 text-xs text-warning-strong">
                Possibly renamed: {appeared(change).toLowerCase()}.
                <Button
                  type="button"
                  variant="ghost"
                  size="sm"
                  onClick={() => decisions.setRenaming(change)}
                >
                  Mark as rename
                </Button>
              </span>
            )}
          </div>
        </TableCell>
        <TableCell className={cn(monoClasses, "text-muted-foreground")}>
          {[change.before, change.after].filter(Boolean).join(" → ")}
        </TableCell>
        <TableCell>
          <Button
            type="button"
            variant="ghost"
            size="sm"
            aria-expanded={open}
            aria-controls={panelId}
            onClick={onToggle}
          >
            {reaches(change.reaches)}
            <ChevronRight
              aria-hidden
              className={cn("transition-transform", open && "rotate-90")}
            />
          </Button>
        </TableCell>
        <TableCell className="text-right">
          {canDecide && (
            <div className="flex justify-end gap-1.5">
              <Button
                type="button"
                size="sm"
                disabled={decisions.pending}
                onClick={() => decisions.requestAccept([change.id])}
              >
                <Check aria-hidden className="text-success-strong" />
                Accept
              </Button>
              <Button
                type="button"
                size="sm"
                disabled={decisions.pending}
                onClick={() => decisions.doReject([change.id])}
              >
                <X aria-hidden className="text-danger-strong" />
                Reject
              </Button>
            </div>
          )}
        </TableCell>
      </TableRow>
      {open && (
        <TableRow id={panelId}>
          <TableCell colSpan={columns} className="bg-primary-subtle">
            <div className="flex flex-col gap-2 py-1">
              <span className="text-sm font-medium">
                Accept will do all of this at once
              </span>
              {impact.isError ? (
                <ErrorText>{impact.error.message}</ErrorText>
              ) : impact.data ? (
                <ImpactList
                  items={impact.data}
                  label="What accepting it does"
                />
              ) : (
                <p className="m-0 text-sm text-muted-foreground">
                  Checking what it reaches…
                </p>
              )}
            </div>
          </TableCell>
        </TableRow>
      )}
    </>
  );
}

function OutcomeStrip({
  outcome,
  onDismiss,
}: {
  outcome: Outcome;
  onDismiss: () => void;
}) {
  return (
    <div
      role="status"
      className="flex items-center gap-2 rounded-md border border-l-2 border-border border-l-success bg-success-subtle px-3 py-2.5 text-sm"
    >
      <CircleCheck
        aria-hidden
        className="size-4 shrink-0 text-success-strong"
      />
      <span>
        {outcome.kind === "accepted" && (
          <>
            <b className="font-medium text-success-strong">
              Accepted {plural(outcome.count, "change", "changes")}
            </b>
            : Staging, Core, Mart and KPIs updated as shown.
          </>
        )}
        {outcome.kind === "rejected" && (
          <>
            <b className="font-medium text-success-strong">
              Rejected {plural(outcome.count, "change", "changes")}
            </b>
            . Rejected additions come back with the next Snapshot.
          </>
        )}
        {outcome.kind === "renamed" && (
          <>
            <b className="font-medium text-success-strong">Marked as rename</b>:{" "}
            <span className={monoClasses}>{outcome.from}</span> →{" "}
            <span className={monoClasses}>{outcome.to}</span>. The rename is
            confirmed on the {outcome.system} Source schema.
          </>
        )}
      </span>
      <Button
        type="button"
        variant="ghost"
        size="icon"
        className="ml-auto shrink-0"
        aria-label="Dismiss"
        onClick={onDismiss}
      >
        <X aria-hidden />
      </Button>
    </div>
  );
}

/** Accepting a removal deletes from the Data Warehouse: the whole impact, then a confirm. */
function RemovalConfirm({
  workspaceId,
  changes,
  decisions,
}: {
  workspaceId: string;
  changes: SourceChange[];
  decisions: SourceChangeDecisions;
}) {
  const ids = decisions.confirming ?? [];
  const impact = useSourceChangesImpact(workspaceId, ids, ids.length > 0);
  const chosen = changes.filter((c) => ids.includes(c.id));
  const single = chosen.length === 1 ? (chosen[0] ?? null) : null;
  const renameable =
    single !== null && renameTargets(single, changes).length > 0
      ? single
      : null;
  return (
    <Dialog
      open={decisions.confirming !== null}
      onOpenChange={(open) => !open && decisions.setConfirming(null)}
    >
      <DialogContent
        role="alertdialog"
        className="w-[min(600px,calc(100%-2rem))]"
      >
        <DialogHeader>
          <DialogTitle>
            {single ? (
              <>
                Accept removal of{" "}
                <span className={monoClasses}>{single.object_label}</span>?
              </>
            ) : (
              `Accept ${chosen.length} changes, including removals?`
            )}
          </DialogTitle>
          <DialogDescription>
            Accepting deletes these from the Data Warehouse and unlinks what
            read them. It can’t be undone.
          </DialogDescription>
        </DialogHeader>
        {impact.isError ? (
          <ErrorText>{impact.error.message}</ErrorText>
        ) : impact.data ? (
          <ImpactList items={impact.data} label="What accepting them does" />
        ) : (
          <p className="m-0 text-sm text-muted-foreground">
            Checking what it reaches…
          </p>
        )}
        {renameable && (
          <Callout tone="warning" icon={<TriangleAlert aria-hidden />}>
            {appeared(renameable)}. If{" "}
            <span className={monoClasses}>{renameable.object_label}</span> was
            renamed rather than removed, mark it as a rename: nothing downstream
            is deleted, the name is rewritten instead.
          </Callout>
        )}
        {decisions.accept.isError && (
          <ErrorText>{decisions.accept.error.message}</ErrorText>
        )}
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button">Cancel</Button>
          </DialogClose>
          {renameable && (
            <Button
              type="button"
              onClick={() => {
                decisions.setConfirming(null);
                decisions.setRenaming(renameable);
              }}
            >
              Mark as rename
            </Button>
          )}
          <Button
            type="button"
            variant="destructive"
            disabled={decisions.accept.isPending}
            onClick={() => decisions.doAccept(ids)}
          >
            Accept and delete
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

/** Which New column (or table) a Removed column (or table) was renamed to. */
function RenameDialog({
  changes,
  decisions,
}: {
  changes: SourceChange[];
  decisions: SourceChangeDecisions;
}) {
  const change = decisions.renaming;
  const targets = change ? renameTargets(change, changes) : [];
  const [chosen, setChosen] = useState<string | null>(null);
  const target = targets.find((t) => t.id === chosen) ?? targets[0] ?? null;
  return (
    <Dialog
      open={change !== null}
      onOpenChange={(open) => {
        if (!open) {
          decisions.setRenaming(null);
          setChosen(null);
        }
      }}
    >
      <DialogContent>
        <DialogHeader>
          <DialogTitle>Mark as rename</DialogTitle>
          <DialogDescription>
            Removed <span className={monoClasses}>{change?.object_label}</span>.
            Which new {change && isTable(change) ? "table" : "column"} is its
            new name? This confirms the rename on the Source schema too, and the
            two rows become one Renamed row.
          </DialogDescription>
        </DialogHeader>
        <fieldset className="m-0 flex flex-col gap-2 border-0 p-0">
          <legend className="mb-1.5 p-0 text-sm font-medium">
            {change && isTable(change)
              ? "New tables in the same schema"
              : "New columns in the same table"}
          </legend>
          {targets.map((t) => (
            <label
              key={t.id}
              className="flex cursor-pointer items-center gap-2 text-sm"
            >
              <input
                type="radio"
                name="rename-target"
                checked={target?.id === t.id}
                onChange={() => setChosen(t.id)}
                className="accent-primary"
              />
              <span className={monoClasses}>{renameName(t)}</span>
              <span className="text-muted-foreground">{t.after}</span>
            </label>
          ))}
        </fieldset>
        {decisions.rename.isError && (
          <ErrorText>{decisions.rename.error.message}</ErrorText>
        )}
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button">Cancel</Button>
          </DialogClose>
          <Button
            type="button"
            variant="primary"
            disabled={!target || decisions.rename.isPending}
            onClick={() =>
              change && target && decisions.doRename(change, target)
            }
          >
            Mark as rename
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
