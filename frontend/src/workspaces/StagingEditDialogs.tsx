"use client";

import { TriangleAlert } from "lucide-react";
import { useState, type FormEvent } from "react";

import { ApiError } from "../api/client";
import {
  usePreviewDwColumnEdit,
  usePreviewDwTableEdit,
  useUpdateDwColumn,
  useUpdateDwTable,
  type DownstreamItem,
  type UpdateDwColumnRequest,
} from "../api/dwModel";
import type {
  StagingMappingColumn,
  StagingMappingTable,
} from "../api/mappings";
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
import { Input } from "../components/ui/input";
import { Label } from "../components/ui/label";
import { toast } from "../components/ui/sonner";
import { DataTypeFields, readDataType } from "./DataTypeFields";
import { EditImpactConfirm } from "./DeleteImpact";
import { Callout, ErrorText, Hint, labelClasses, monoClasses } from "./parts";
import { flagLabel, isTypeFlag, openFlags } from "./stagingReview";
import { misfit } from "./stagingTypeFit";

type DataType = StagingMappingColumn["data_type"];

/** An edit that reaches downstream, waiting for its confirm. */
type Reached = { items: DownstreamItem[]; save: () => void } | null;

/** The flag callouts of an object, each with its "keep as generated" tick. */
function FlagCallouts({
  flags,
  kept,
  onKeep,
  lockedType,
}: {
  flags: ReturnType<typeof openFlags>;
  kept: Set<string>;
  onKeep: (code: string, on: boolean) => void;
  /** A hashed column: its type flags cannot be fixed by editing the type. */
  lockedType: boolean;
}) {
  return (
    <>
      {flags.map((flag) => {
        const type = isTypeFlag(flag.code);
        const id = `keep-flag-${flag.code}`;
        return (
          <Callout
            key={flag.code}
            tone="warning"
            icon={<TriangleAlert aria-hidden />}
          >
            <span>
              <b className="font-medium text-warning-strong">
                {flagLabel(flag.code)}
              </b>{" "}
              {flag.message}{" "}
              {type && lockedType
                ? "The column is hashed, so its type stays char(64)."
                : `Change the ${type ? "type" : "name"} below, or keep the generated one.`}
            </span>
            <span className="flex items-center gap-2">
              <Checkbox
                id={id}
                checked={kept.has(flag.code)}
                onCheckedChange={(checked) =>
                  onKeep(flag.code, checked === true)
                }
              />
              <Label htmlFor={id} className="font-medium">
                Keep as generated: I checked it
              </Label>
            </span>
          </Callout>
        );
      })}
    </>
  );
}

/** The codes ticked so far, and a way to tick one. */
function useKept() {
  const [kept, setKept] = useState<Set<string>>(new Set());
  const keep = (code: string, on: boolean) =>
    setKept((current) => {
      const next = new Set(current);
      if (on) {
        next.add(code);
      } else {
        next.delete(code);
      }
      return next;
    });
  return [kept, keep] as const;
}

/** Two spellings of one type (a missing number or null) compare equal. */
const same = (a: DataType, b: DataType) =>
  a.type === b.type &&
  (a.length ?? null) === (b.length ?? null) &&
  (a.precision ?? null) === (b.precision ?? null) &&
  (a.scale ?? null) === (b.scale ?? null);

/** Where an API error shows: under the Name field, or as a line of its own. */
function problem(error: Error | null) {
  if (!error) {
    return { name: null, other: null };
  }
  if (!(error instanceof ApiError)) {
    return { name: null, other: error.message };
  }
  if (error.code === "version_conflict") {
    return {
      name: null,
      other:
        "Someone else changed this since you opened it. The latest version is loaded; check it and save again.",
    };
  }
  const field = (error.details as { field?: string } | null | undefined)?.field;
  return field === "name" || error.code === "name_taken"
    ? { name: error.message, other: null }
    : { name: null, other: error.message };
}

const isConflict = (error: Error) =>
  error instanceof ApiError && error.code === "version_conflict";

/** Edit a Staging column's name, data type and nullability; an edit, or keeping the generated value, resolves its review flags. */
export function EditColumnDialog({
  workspaceId,
  table,
  column,
  limit,
  onClose,
  onStale,
}: {
  workspaceId: string;
  table: StagingMappingTable;
  /** Null while closed. */
  column: StagingMappingColumn | null;
  limit: number;
  onClose: () => void;
  /** Called on a version conflict, to load the latest. */
  onStale: () => void;
}) {
  return (
    <Dialog open={column !== null} onOpenChange={(open) => !open && onClose()}>
      <DialogContent>
        {column && (
          <ColumnForm
            // Another column starts with fresh fields.
            key={column.column_id}
            workspaceId={workspaceId}
            table={table}
            column={column}
            limit={limit}
            onClose={onClose}
            onStale={onStale}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

function ColumnForm({
  workspaceId,
  table,
  column,
  limit,
  onClose,
  onStale,
}: {
  workspaceId: string;
  table: StagingMappingTable;
  column: StagingMappingColumn;
  limit: number;
  onClose: () => void;
  onStale: () => void;
}) {
  const update = useUpdateDwColumn(workspaceId, table.table_id);
  const preview = usePreviewDwColumnEdit(workspaceId, table.table_id);
  // What a rename, retype or nullability change does downstream, shown for confirming first.
  const [reached, setReached] = useState<Reached>(null);
  const hashed = column.mapping_type === "hashed";
  const [name, setName] = useState(column.column_name);
  const [type, setType] = useState(column.data_type.type);
  const [nullable, setNullable] = useState(column.is_nullable);
  const [typed, setTyped] = useState<DataType>(column.data_type);
  const flags = openFlags(column);
  const [kept, keep] = useKept();
  const source = [
    table.source_db_schema,
    table.source_table_name,
    column.source_column_name,
  ]
    .filter(Boolean)
    .join(".");
  const shown = problem(update.error);
  const fit =
    column.mapping_type === "direct" && column.source_type
      ? misfit(column.source_type, typed)
      : null;

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const body: UpdateDwColumnRequest = { version: column.version };
    const trimmed = name.trim();
    if (trimmed !== column.column_name) {
      body.name = trimmed;
    }
    if (!hashed) {
      const dataType = readDataType(new FormData(event.currentTarget), type);
      if (!same(dataType, column.data_type)) {
        body.data_type = dataType;
      }
    }
    if (nullable !== column.is_nullable) {
      body.is_nullable = nullable;
    }
    if (kept.size > 0) {
      body.keep_flags = [...kept];
    }
    const save = () =>
      update.mutate(
        { columnId: column.column_id, body },
        {
          onSuccess: () => {
            toast.success("Saved.");
            onClose();
          },
          onError: (error) => isConflict(error) && onStale(),
        },
      );
    if (
      body.name === undefined &&
      body.data_type === undefined &&
      body.is_nullable === undefined
    ) {
      save();
      return;
    }
    preview.mutate(
      {
        columnId: column.column_id,
        body: {
          name: body.name,
          data_type: body.data_type,
          is_nullable: body.is_nullable,
        },
      },
      {
        onSuccess: (items) =>
          items.length > 0 ? setReached({ items, save }) : save(),
      },
    );
  }

  return (
    <form
      className="flex flex-col gap-3.5"
      onSubmit={onSubmit}
      onChange={(event) => {
        const data = new FormData(event.currentTarget);
        setTyped(readDataType(data, String(data.get("data_type") ?? type)));
      }}
    >
      <DialogHeader>
        <DialogTitle>Edit column</DialogTitle>
        <DialogDescription className={monoClasses}>
          {table.table_name}.{column.column_name}
        </DialogDescription>
      </DialogHeader>
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 rounded-md border border-border bg-surface px-3 py-2 text-sm">
        <span className="text-muted-foreground">Source</span>
        <span className={monoClasses}>{source}</span>
        <span className={`${monoClasses} text-muted-foreground`}>
          {column.source_data_type}
        </span>
        {hashed && (
          <Badge variant="danger">Hashed · type fixed at char(64)</Badge>
        )}
      </div>
      <FlagCallouts
        flags={flags}
        kept={kept}
        onKeep={keep}
        lockedType={hashed}
      />
      <label className={labelClasses}>
        Name
        <Input
          name="name"
          required
          maxLength={128}
          value={name}
          autoComplete="off"
          spellCheck={false}
          className="font-mono"
          aria-invalid={shown.name !== null}
          onChange={(e) => setName(e.target.value)}
        />
        {shown.name && <ErrorText>{shown.name}</ErrorText>}
      </label>
      <DataTypeFields
        type={type}
        onTypeChange={setType}
        initial={column.data_type}
        disabled={hashed}
        inline
      />
      {fit && (
        <p
          role="alert"
          className={`text-sm ${fit.kind === "incompatible" ? "text-danger-strong" : "text-warning-strong"}`}
        >
          {fit.kind === "incompatible"
            ? fit.message.replace(/\.$/, "; the load would fail.")
            : fit.message}
        </p>
      )}
      <div className="flex items-center gap-2">
        <Checkbox
          id="staging-nullable"
          checked={nullable}
          onCheckedChange={(checked) => setNullable(checked === true)}
        />
        <Label htmlFor="staging-nullable">Nullable</Label>
      </div>
      <Hint className="text-xs text-subtle-foreground">
        Lower case, up to {limit} bytes. Your edits are kept: when a later
        Snapshot changes this source column, Source changes lists it for you to
        accept or reject.
      </Hint>
      {shown.other && <ErrorText>{shown.other}</ErrorText>}
      <DialogFooter>
        <DialogClose asChild>
          <Button type="button" variant="ghost">
            Cancel
          </Button>
        </DialogClose>
        <Button
          type="submit"
          variant="primary"
          disabled={update.isPending || preview.isPending || name.trim() === ""}
        >
          Save
        </Button>
      </DialogFooter>
      <EditImpactConfirm
        items={reached?.items ?? null}
        pending={update.isPending}
        error={update.isError ? update.error.message : null}
        onCancel={() => setReached(null)}
        onConfirm={() => reached?.save()}
      />
    </form>
  );
}

/** Rename a Staging Table. */
export function RenameTableDialog({
  workspaceId,
  table,
  limit,
  open,
  onClose,
  onStale,
}: {
  workspaceId: string;
  table: StagingMappingTable;
  limit: number;
  open: boolean;
  onClose: () => void;
  onStale: () => void;
}) {
  return (
    <Dialog open={open} onOpenChange={(next) => !next && onClose()}>
      <DialogContent>
        {open && (
          <TableForm
            key={table.table_id}
            workspaceId={workspaceId}
            table={table}
            limit={limit}
            onClose={onClose}
            onStale={onStale}
          />
        )}
      </DialogContent>
    </Dialog>
  );
}

function TableForm({
  workspaceId,
  table,
  limit,
  onClose,
  onStale,
}: {
  workspaceId: string;
  table: StagingMappingTable;
  limit: number;
  onClose: () => void;
  onStale: () => void;
}) {
  const update = useUpdateDwTable(workspaceId, table.table_id);
  const preview = usePreviewDwTableEdit(workspaceId, table.table_id);
  // What a rename does downstream, shown for confirming before it is saved.
  const [reached, setReached] = useState<Reached>(null);
  const [name, setName] = useState(table.table_name);
  const flags = openFlags(table);
  const [kept, keep] = useKept();
  const source = [table.source_db_schema, table.source_table_name]
    .filter(Boolean)
    .join(".");
  const shown = problem(update.error);

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const renamed = name.trim() !== table.table_name;
    const save = () =>
      update.mutate(
        {
          version: table.version,
          ...(renamed ? { name: name.trim() } : {}),
          ...(kept.size > 0 ? { keep_flags: [...kept] } : {}),
        },
        {
          onSuccess: () => {
            toast.success("Saved.");
            onClose();
          },
          onError: (error) => isConflict(error) && onStale(),
        },
      );
    if (!renamed) {
      save();
      return;
    }
    // A rename may reach what reads the table: confirm what it does first.
    preview.mutate(
      { name: name.trim() },
      {
        onSuccess: (items) =>
          items.length > 0 ? setReached({ items, save }) : save(),
      },
    );
  }

  return (
    <form className="flex flex-col gap-3.5" onSubmit={onSubmit}>
      <DialogHeader>
        <DialogTitle>Rename table</DialogTitle>
        <DialogDescription>
          {source ? (
            <>
              from <span className={monoClasses}>{source}</span>
            </>
          ) : (
            "A Staging Table"
          )}
        </DialogDescription>
      </DialogHeader>
      <FlagCallouts
        flags={flags}
        kept={kept}
        onKeep={keep}
        lockedType={false}
      />
      <label className={labelClasses}>
        Name
        <Input
          name="name"
          required
          maxLength={128}
          value={name}
          autoComplete="off"
          spellCheck={false}
          className="font-mono"
          aria-invalid={shown.name !== null}
          onChange={(e) => setName(e.target.value)}
        />
        {shown.name && <ErrorText>{shown.name}</ErrorText>}
      </label>
      <Hint className="text-xs text-subtle-foreground">
        Starts with stg_, lower case, up to {limit} bytes.
      </Hint>
      {shown.other && <ErrorText>{shown.other}</ErrorText>}
      <DialogFooter>
        <DialogClose asChild>
          <Button type="button" variant="ghost">
            Cancel
          </Button>
        </DialogClose>
        <Button
          type="submit"
          variant="primary"
          disabled={
            update.isPending ||
            preview.isPending ||
            name.trim() === "" ||
            (name.trim() === table.table_name && kept.size === 0)
          }
        >
          Save
        </Button>
      </DialogFooter>
      <EditImpactConfirm
        items={reached?.items ?? null}
        pending={update.isPending}
        error={update.isError ? update.error.message : null}
        onCancel={() => setReached(null)}
        onConfirm={() => reached?.save()}
      />
    </form>
  );
}
