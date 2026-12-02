"use client";

import { useState, type FormEvent } from "react";

import { ApiError } from "../api/client";
import {
  ADDITIVITY_LABELS,
  COLUMN_ROLE_LABELS,
  FACT_TYPE_LABELS,
  useCreateDwColumn,
  useCreateDwTable,
  useDeleteDwColumn,
  useDeleteDwTable,
  useUpdateDwColumn,
  useUpdateDwTable,
  type CreateDwColumnRequest,
  type CreateDwTableRequest,
  type DwColumn,
  type DwLayer,
  type DwTable,
  type DwTableSummary,
  type UpdateDwColumnRequest,
} from "../api/dwModel";
import { Button } from "../components/ui/button";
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
import { toast } from "../components/ui/sonner";
import { Textarea } from "../components/ui/textarea";
import { DataTypeFields, readDataType } from "./DataTypeFields";
import {
  ErrorText,
  NativeSelect,
  checkClasses,
  checkLabelClasses,
  labelClasses,
  monoClasses,
} from "./parts";

export const LAYER_LABELS: Record<DwLayer, string> = {
  staging: "Staging",
  core: "Core",
  mart: "Mart",
};

export type Reference = Pick<DwTableSummary, "id" | "name" | "layer">;

/** The controls of a dialog's form, stacked. */
const formClasses = "flex flex-col gap-3.5";

function FormDialog({
  open,
  onOpenChange,
  title,
  description,
  children,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: string;
  description?: string;
  children: React.ReactNode;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="w-[min(520px,calc(100%-2rem))]">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          {description && <DialogDescription>{description}</DialogDescription>}
        </DialogHeader>
        {children}
      </DialogContent>
    </Dialog>
  );
}

/** Today's Add table form, as a dialog (owners and editors). */
export function AddTableDialog({
  workspaceId,
  layer,
  open,
  onOpenChange,
  onAdded,
}: {
  workspaceId: string;
  layer: DwLayer;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onAdded: (table: DwTable) => void;
}) {
  const create = useCreateDwTable(workspaceId);
  const [kind, setKind] = useState<CreateDwTableRequest["kind"]>("fact");

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const get = (name: string) => String(data.get(name) ?? "");
    const body: CreateDwTableRequest = { layer, name: get("name"), kind };
    if (kind === "fact") {
      body.grain = get("grain");
      body.fact_type = get("fact_type") as CreateDwTableRequest["fact_type"];
    }
    if (kind === "dimension") {
      body.scd_type = Number(get("scd_type"));
      if (data.get("is_conformed")) {
        body.is_conformed = true;
      }
    }
    create.mutate(body, {
      onSuccess: (table) => {
        form.reset();
        setKind("fact");
        onOpenChange(false);
        onAdded(table);
      },
    });
  }

  return (
    <FormDialog
      open={open}
      onOpenChange={(next) => {
        create.reset();
        onOpenChange(next);
      }}
      title="Add a table"
      description={`A fact, dimension or bridge of the ${LAYER_LABELS[layer]} Layer.`}
    >
      <form className={formClasses} onSubmit={onSubmit} aria-label="Add table">
        <label className={labelClasses}>
          Name
          <Input name="name" required maxLength={128} />
        </label>
        <label className={labelClasses}>
          Kind
          <NativeSelect
            name="kind"
            value={kind}
            onChange={(e) => setKind(e.target.value as CreateDwTableRequest["kind"])}
          >
            <option value="fact">Fact</option>
            <option value="dimension">Dimension</option>
            <option value="bridge">Bridge</option>
          </NativeSelect>
        </label>
        {kind === "fact" && (
          <>
            <label className={labelClasses}>
              Grain
              <Input name="grain" required maxLength={1000} placeholder="One row per…" />
            </label>
            <label className={labelClasses}>
              Fact type
              <NativeSelect name="fact_type" required defaultValue="">
                <option value="" disabled>
                  Choose…
                </option>
                {Object.entries(FACT_TYPE_LABELS).map(([value, text]) => (
                  <option key={value} value={value}>
                    {text}
                  </option>
                ))}
              </NativeSelect>
            </label>
          </>
        )}
        {kind === "dimension" && (
          <>
            <label className={labelClasses}>
              SCD type
              <NativeSelect name="scd_type" defaultValue="1">
                <option value="0">0 (fixed)</option>
                <option value="1">1 (overwrite)</option>
                <option value="2">2 (keep history)</option>
              </NativeSelect>
            </label>
            <label className={checkLabelClasses}>
              <input type="checkbox" className={checkClasses} name="is_conformed" /> Conformed
              dimension
            </label>
          </>
        )}
        {create.isError && <ErrorText>{create.error.message}</ErrorText>}
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button">Cancel</Button>
          </DialogClose>
          <Button type="submit" variant="primary" disabled={create.isPending}>
            Add table
          </Button>
        </DialogFooter>
      </form>
    </FormDialog>
  );
}

/** Today's Edit table form, as a dialog (owners and editors). */
export function EditTableDialog({
  workspaceId,
  table,
  open,
  onOpenChange,
  reload,
}: {
  workspaceId: string;
  table: DwTable;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  reload: () => void;
}) {
  const update = useUpdateDwTable(workspaceId, table.id);
  const conflict = update.error instanceof ApiError && update.error.code === "version_conflict";

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const get = (name: string) => String(data.get(name) ?? "");
    update.mutate(
      {
        version: table.version,
        name: get("name"),
        description: get("description"),
        ...(table.kind === "fact"
          ? {
              grain: get("grain"),
              fact_type: get("fact_type") as NonNullable<DwTable["fact_type"]>,
            }
          : {}),
        ...(table.kind === "dimension"
          ? {
              scd_type: Number(get("scd_type")),
              is_conformed: data.get("is_conformed") !== null,
            }
          : {}),
      },
      {
        onSuccess: () => {
          toast.success("Saved.");
          onOpenChange(false);
        },
      },
    );
  }

  return (
    <FormDialog
      open={open}
      onOpenChange={(next) => {
        update.reset();
        onOpenChange(next);
      }}
      title="Edit table"
    >
      <form
        // A new version (saved, or reloaded) refills the inputs.
        key={`${table.id}-${table.version}`}
        className={formClasses}
        onSubmit={onSubmit}
        aria-label={`Edit ${table.name}`}
      >
        <label className={labelClasses}>
          Name
          <Input name="name" required maxLength={128} defaultValue={table.name} />
        </label>
        <label className={labelClasses}>
          Description
          <Textarea name="description" rows={2} maxLength={4000} defaultValue={table.description} />
        </label>
        {table.kind === "fact" && (
          <>
            <label className={labelClasses}>
              Grain
              <Input name="grain" required maxLength={1000} defaultValue={table.grain ?? ""} />
            </label>
            <label className={labelClasses}>
              Fact type
              <NativeSelect name="fact_type" defaultValue={table.fact_type ?? "transactional"}>
                {Object.entries(FACT_TYPE_LABELS).map(([value, text]) => (
                  <option key={value} value={value}>
                    {text}
                  </option>
                ))}
              </NativeSelect>
            </label>
          </>
        )}
        {table.kind === "dimension" && (
          <>
            <label className={labelClasses}>
              SCD type
              <NativeSelect name="scd_type" defaultValue={String(table.scd_type ?? 1)}>
                <option value="0">0 (fixed)</option>
                <option value="1">1 (overwrite)</option>
                <option value="2">2 (keep history)</option>
              </NativeSelect>
            </label>
            <label className={checkLabelClasses}>
              <Input
                type="checkbox"
                className={checkClasses}
                name="is_conformed"
                defaultChecked={table.is_conformed}
              />{" "}
              Conformed dimension
            </label>
          </>
        )}
        {conflict ? (
          <div role="alert" className="flex flex-col items-start gap-2 text-sm text-danger-strong">
            <p>
              Someone else changed this table since you opened it. Reload it to see their
              changes, then edit again.
            </p>
            <Button
              type="button"
              size="sm"
              onClick={() => {
                update.reset();
                reload();
              }}
            >
              Reload
            </Button>
          </div>
        ) : (
          update.isError && <ErrorText>{update.error.message}</ErrorText>
        )}
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button">Cancel</Button>
          </DialogClose>
          <Button type="submit" variant="primary" disabled={update.isPending}>
            Save
          </Button>
        </DialogFooter>
      </form>
    </FormDialog>
  );
}

/** Today's Add column form, as a dialog (owners and editors). */
export function AddColumnDialog({
  workspaceId,
  table,
  references,
  open,
  onOpenChange,
}: {
  workspaceId: string;
  table: DwTable;
  references: Reference[];
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const create = useCreateDwColumn(workspaceId, table.id);
  const [dataType, setDataType] = useState<string>("string");
  const [role, setRole] = useState<keyof typeof COLUMN_ROLE_LABELS>("attribute");
  const roles = (Object.keys(COLUMN_ROLE_LABELS) as (keyof typeof COLUMN_ROLE_LABELS)[]).filter(
    (r) => table.kind === "fact" || (r !== "measure" && r !== "degenerate_dimension"),
  );

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const get = (name: string) => String(data.get(name) ?? "").trim();
    const type: CreateDwColumnRequest["data_type"] = readDataType(data, dataType);
    const body: CreateDwColumnRequest = {
      name: get("name"),
      data_type: type,
      role,
      is_nullable: data.get("is_nullable") !== null,
    };
    if (role === "measure" && get("additivity")) {
      body.additivity = get("additivity") as CreateDwColumnRequest["additivity"];
    }
    if (role === "fk") {
      body.references_table_id = get("references_table_id") || null;
      if (get("role_name")) {
        body.role_name = get("role_name");
      }
    }
    if (get("semantic_type")) {
      body.semantic_type = get("semantic_type");
    }
    if (get("description")) {
      body.description = get("description");
    }
    create.mutate(body, {
      onSuccess: () => {
        form.reset();
        onOpenChange(false);
      },
    });
  }

  return (
    <FormDialog
      open={open}
      onOpenChange={(next) => {
        create.reset();
        onOpenChange(next);
      }}
      title="Add a column"
      description={`To ${table.name}.`}
    >
      <form className={formClasses} onSubmit={onSubmit} aria-label="Add column">
        <label className={labelClasses}>
          Name
          <Input name="name" required maxLength={128} />
        </label>
        <DataTypeFields type={dataType} onTypeChange={setDataType} />
        <label className={labelClasses}>
          Role
          <NativeSelect
            name="role"
            value={role}
            onChange={(e) => setRole(e.target.value as keyof typeof COLUMN_ROLE_LABELS)}
          >
            {roles.map((value) => (
              <option key={value} value={value}>
                {COLUMN_ROLE_LABELS[value]}
              </option>
            ))}
          </NativeSelect>
        </label>
        {role === "measure" && (
          <label className={labelClasses}>
            Additivity
            <NativeSelect name="additivity" defaultValue="">
              <option value="">Not declared</option>
              {Object.entries(ADDITIVITY_LABELS).map(([value, text]) => (
                <option key={value} value={value}>
                  {text}
                </option>
              ))}
            </NativeSelect>
          </label>
        )}
        {role === "fk" && (
          <>
            <label className={labelClasses}>
              References
              <NativeSelect name="references_table_id" required defaultValue="">
                <option value="" disabled>
                  Choose a dimension…
                </option>
                {references.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.name} ({LAYER_LABELS[r.layer]})
                  </option>
                ))}
              </NativeSelect>
            </label>
            <label className={labelClasses}>
              Role name
              <Input name="role_name" maxLength={128} placeholder="order_date" />
            </label>
          </>
        )}
        <label className={labelClasses}>
          Semantic type
          <Input name="semantic_type" maxLength={64} placeholder="amount, quantity…" />
        </label>
        <label className={labelClasses}>
          Description
          <Input name="description" maxLength={4000} />
        </label>
        <label className={checkLabelClasses}>
          <input type="checkbox" className={checkClasses} name="is_nullable" defaultChecked />{" "}
          Nullable
        </label>
        {create.isError && <ErrorText>{create.error.message}</ErrorText>}
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button">Cancel</Button>
          </DialogClose>
          <Button type="submit" variant="primary" disabled={create.isPending}>
            Add column
          </Button>
        </DialogFooter>
      </form>
    </FormDialog>
  );
}

type DataType = DwColumn["data_type"];

/** Two spellings of one type (a missing number or null) compare equal. */
const sameType = (a: DataType, b: DataType) =>
  a.type === b.type &&
  (a.length ?? null) === (b.length ?? null) &&
  (a.precision ?? null) === (b.precision ?? null) &&
  (a.scale ?? null) === (b.scale ?? null);

/**
 * Edit one column (owners and editors): the Add column fields, filled in. Only the fields
 * you change are sent, so only those count as your edits. Delete column lives here too.
 */
export function EditColumnDialog({
  workspaceId,
  table,
  column,
  references,
  onOpenChange,
  reload,
}: {
  workspaceId: string;
  table: DwTable;
  /** The column being edited; null keeps the dialog closed. */
  column: DwColumn | null;
  references: Reference[];
  onOpenChange: (open: boolean) => void;
  reload: () => void;
}) {
  return (
    <FormDialog
      open={column !== null}
      onOpenChange={onOpenChange}
      title="Edit column"
      description={column ? `${table.name}.${column.name}` : undefined}
    >
      {column && (
        <EditColumnForm
          // A new version (saved, or reloaded) refills the inputs.
          key={`${column.id}-${column.version}`}
          workspaceId={workspaceId}
          table={table}
          column={column}
          references={references}
          onClose={() => onOpenChange(false)}
          reload={reload}
        />
      )}
    </FormDialog>
  );
}

function EditColumnForm({
  workspaceId,
  table,
  column,
  references,
  onClose,
  reload,
}: {
  workspaceId: string;
  table: DwTable;
  column: DwColumn;
  references: Reference[];
  onClose: () => void;
  reload: () => void;
}) {
  const update = useUpdateDwColumn(workspaceId, table.id);
  const remove = useDeleteDwColumn(workspaceId, table.id);
  const conflict = update.error instanceof ApiError && update.error.code === "version_conflict";
  const [dataType, setDataType] = useState<string>(column.data_type.type);
  const [role, setRole] = useState<string>(column.role);
  const roles: string[] = (
    Object.keys(COLUMN_ROLE_LABELS) as (keyof typeof COLUMN_ROLE_LABELS)[]
  ).filter((r) => table.kind === "fact" || (r !== "measure" && r !== "degenerate_dimension"));
  if (!roles.includes(column.role)) {
    roles.unshift(column.role);
  }
  const roleLabel = (r: string) =>
    (COLUMN_ROLE_LABELS as Record<string, string>)[r] ?? r.replaceAll("_", " ");

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const get = (name: string) => String(data.get(name) ?? "").trim();
    const body: UpdateDwColumnRequest = { version: column.version };
    if (get("name") !== column.name) {
      body.name = get("name");
    }
    const type = readDataType(data, dataType);
    if (!sameType(type, column.data_type)) {
      body.data_type = type;
    }
    if (role !== column.role) {
      body.role = role as UpdateDwColumnRequest["role"];
    }
    const nullable = data.get("is_nullable") !== null;
    if (nullable !== column.is_nullable) {
      body.is_nullable = nullable;
    }
    if (role === "measure") {
      const additivity = (get("additivity") || null) as DwColumn["additivity"];
      if (additivity !== (column.additivity ?? null)) {
        body.additivity = additivity;
      }
    }
    if (role === "fk") {
      const target = get("references_table_id") || null;
      if (target !== (column.references_table_id ?? null)) {
        body.references_table_id = target;
      }
      const roleName = get("role_name") || null;
      if (roleName !== (column.role_name ?? null)) {
        body.role_name = roleName;
      }
    }
    const semantic = get("semantic_type") || null;
    if (semantic !== (column.semantic_type ?? null)) {
      body.semantic_type = semantic;
    }
    if (get("description") !== (column.description ?? "")) {
      body.description = get("description");
    }
    if (Object.keys(body).length === 1) {
      onClose();
      return;
    }
    update.mutate(
      { columnId: column.id, body },
      {
        onSuccess: () => {
          toast.success("Saved.");
          onClose();
        },
      },
    );
  }

  return (
    <form className={formClasses} onSubmit={onSubmit} aria-label={`Edit ${column.name}`}>
      <label className={labelClasses}>
        Name
        <Input
          name="name"
          required
          maxLength={128}
          defaultValue={column.name}
          autoComplete="off"
          spellCheck={false}
          className="font-mono"
        />
      </label>
      <DataTypeFields type={dataType} onTypeChange={setDataType} initial={column.data_type} />
      <label className={labelClasses}>
        Role
        <NativeSelect name="role" value={role} onChange={(e) => setRole(e.target.value)}>
          {roles.map((value) => (
            <option key={value} value={value}>
              {roleLabel(value)}
            </option>
          ))}
        </NativeSelect>
      </label>
      {role === "measure" && (
        <label className={labelClasses}>
          Additivity
          <NativeSelect name="additivity" defaultValue={column.additivity ?? ""}>
            <option value="">Not declared</option>
            {Object.entries(ADDITIVITY_LABELS).map(([value, text]) => (
              <option key={value} value={value}>
                {text}
              </option>
            ))}
          </NativeSelect>
        </label>
      )}
      {role === "fk" && (
        <>
          <label className={labelClasses}>
            References
            <NativeSelect
              name="references_table_id"
              required
              defaultValue={column.references_table_id ?? ""}
            >
              <option value="" disabled>
                Choose a dimension…
              </option>
              {references.map((r) => (
                <option key={r.id} value={r.id}>
                  {r.name} ({LAYER_LABELS[r.layer]})
                </option>
              ))}
            </NativeSelect>
          </label>
          <label className={labelClasses}>
            Role name
            <Input
              name="role_name"
              maxLength={128}
              placeholder="order_date"
              defaultValue={column.role_name ?? ""}
            />
          </label>
        </>
      )}
      <label className={labelClasses}>
        Semantic type
        <Input
          name="semantic_type"
          maxLength={64}
          placeholder="amount, quantity…"
          defaultValue={column.semantic_type ?? ""}
        />
      </label>
      <label className={labelClasses}>
        Description
        <Input name="description" maxLength={4000} defaultValue={column.description ?? ""} />
      </label>
      <label className={checkLabelClasses}>
        <input
          type="checkbox"
          className={checkClasses}
          name="is_nullable"
          defaultChecked={column.is_nullable}
        />{" "}
        Nullable
      </label>
      {conflict ? (
        <div role="alert" className="flex flex-col items-start gap-2 text-sm text-danger-strong">
          <p>
            Someone else changed this column since you opened it. Reload it to see their changes,
            then edit again.
          </p>
          <Button
            type="button"
            size="sm"
            onClick={() => {
              update.reset();
              reload();
            }}
          >
            Reload
          </Button>
        </div>
      ) : (
        update.isError && <ErrorText>{update.error.message}</ErrorText>
      )}
      {remove.isError && <ErrorText>{remove.error.message}</ErrorText>}
      <DialogFooter>
        <Button
          type="button"
          variant="destructive"
          className="sm:me-auto"
          disabled={remove.isPending}
          onClick={() => remove.mutate(column.id, { onSuccess: onClose })}
        >
          Delete column
        </Button>
        <DialogClose asChild>
          <Button type="button">Cancel</Button>
        </DialogClose>
        <Button type="submit" variant="primary" disabled={update.isPending}>
          Save
        </Button>
      </DialogFooter>
    </form>
  );
}

/** Delete a table (owners only, as today): a generated table is never suggested again. */
export function DeleteTableDialog({
  workspaceId,
  table,
  open,
  onOpenChange,
  onDeleted,
}: {
  workspaceId: string;
  table: DwTable;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onDeleted: () => void;
}) {
  const remove = useDeleteDwTable(workspaceId, table.id);
  return (
    <Dialog
      open={open}
      onOpenChange={(next) => {
        remove.reset();
        onOpenChange(next);
      }}
    >
      <DialogContent className="w-[min(520px,calc(100%-2rem))]">
        <DialogHeader>
          <DialogTitle>
            Delete{" "}
            <span className={monoClasses}>
              {table.layer}.{table.name}
            </span>
            ?
          </DialogTitle>
          <DialogDescription>
            A generated table you delete is never suggested again by a later run.
          </DialogDescription>
        </DialogHeader>
        {remove.isError && <ErrorText>{remove.error.message}</ErrorText>}
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button">Cancel</Button>
          </DialogClose>
          <Button
            type="button"
            variant="primary"
            disabled={remove.isPending}
            onClick={() =>
              remove.mutate(undefined, {
                onSuccess: () => {
                  onOpenChange(false);
                  onDeleted();
                },
              })
            }
          >
            Delete table
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
