"use client";

import { ArrowDown, ArrowUp, Info, Plus, Trash2, UserRound, X } from "lucide-react";
import { useState, type FormEvent, type ReactNode } from "react";

import { ApiError } from "../api/client";
import {
  ADDITIVITY_LABELS,
  FACT_TYPE_LABELS,
  indexName,
  useCreateDwColumn,
  useCreateDwIndex,
  useCreateDwTable,
  useDeleteDwColumn,
  useDeleteDwIndex,
  useDeleteDwTable,
  useUpdateDwColumn,
  useUpdateDwIndex,
  usePreviewDwColumnEdit,
  usePreviewDwTableEdit,
  useUpdateDwTable,
  type CreateDwColumnRequest,
  type CreateDwTableRequest,
  type DwColumn,
  type DwIndex,
  type DwLayer,
  type DwTable,
  type DownstreamItem,
  type DwTableSummary,
  type UpdateDwColumnRequest,
} from "../api/dwModel";
import { Badge } from "../components/ui/badge";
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
import { typeText } from "../lib/typeText";
import { cn } from "../lib/utils";
import { DataTypeFields, readDataType } from "./DataTypeFields";
import { DeleteImpact, EditImpactConfirm } from "./DeleteImpact";
import { Callout, ErrorText, NativeSelect, checkClasses, monoClasses } from "./parts";

export const LAYER_LABELS: Record<DwLayer, string> = {
  staging: "Staging",
  core: "Core",
  mart: "Mart",
};

export type Reference = Pick<DwTableSummary, "id" | "name" | "layer">;

/** The controls of a dialog's form, stacked. */
const formClasses = "flex flex-col gap-4";

/** A form field's label line; an optional field says so after it. */
const fieldLabelClasses = "flex flex-col gap-1.5 text-sm font-medium";
const hintClasses = "text-xs font-normal text-subtle-foreground";
const legendClasses = "mb-1.5 p-0 text-sm font-medium";
/** A tinted group of the fields one choice opens (a fact's grain, a measure's additivity). */
const panelClasses = "flex flex-col gap-3 rounded-lg border border-border bg-surface p-3";

function Optional() {
  return <span className="font-normal text-subtle-foreground"> optional</span>;
}

function FormDialog({
  open,
  onOpenChange,
  title,
  description,
  children,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  title: ReactNode;
  description?: ReactNode;
  children: ReactNode;
}) {
  return (
    <Dialog open={open} onOpenChange={onOpenChange}>
      <DialogContent className="w-[min(600px,calc(100%-2rem))] pb-0">
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          {description && (
            <DialogDescription asChild>
              <div className="flex flex-wrap items-center gap-1.5 text-sm">{description}</div>
            </DialogDescription>
          )}
        </DialogHeader>
        {children}
      </DialogContent>
    </Dialog>
  );
}

/** The form's buttons, kept in view at the bottom of a long form. */
function FormFooter({ children }: { children: ReactNode }) {
  return (
    <DialogFooter className="sticky bottom-0 -mx-5 mt-1 flex-wrap items-center border-t border-border bg-surface-raised px-5 py-3">
      {children}
    </DialogFooter>
  );
}

/** One-of choices as cards: a radio, a name and what it means. */
function ChoiceCards<T extends string>({
  name,
  legend,
  value,
  options,
  onChange,
}: {
  name: string;
  legend: string;
  value: T;
  options: readonly { value: T; label: string; help: string }[];
  onChange: (value: T) => void;
}) {
  return (
    <fieldset className="m-0 min-w-0 border-0 p-0">
      <legend className={legendClasses}>{legend}</legend>
      <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
        {options.map((option) => (
          <label
            key={option.value}
            className="relative flex cursor-pointer flex-col gap-0.5 rounded-lg border border-border-strong bg-surface-raised py-2.5 ps-9 pe-3 text-sm hover:bg-muted has-checked:border-primary has-checked:bg-primary-subtle has-focus-visible:outline-2 has-focus-visible:outline-primary"
          >
            <input
              type="radio"
              name={name}
              value={option.value}
              checked={value === option.value}
              onChange={() => onChange(option.value)}
              className="absolute start-3 top-3 m-0 size-4 accent-primary focus-visible:outline-none"
            />
            <span className="font-medium">{option.label}</span>
            <span className="text-xs text-muted-foreground">{option.help}</span>
          </label>
        ))}
      </div>
    </fieldset>
  );
}

function InfoNote({ children }: { children: ReactNode }) {
  return (
    <Callout
      icon={<Info aria-hidden />}
      className="bg-info-subtle text-foreground [&>svg]:text-info-strong"
    >
      <p className="m-0 text-xs">{children}</p>
    </Callout>
  );
}

/** On an edit form: what the member changes becomes theirs. */
function YourEditNote() {
  return (
    <Callout
      icon={<UserRound aria-hidden />}
      className="bg-primary-subtle text-foreground [&>svg]:text-primary"
    >
      <p className="m-0 text-xs">
        What you change here is marked as your edit. A later run never changes it on its own: its
        change to it is marked ⚠ and overwrites your edit only if you accept it.
      </p>
    </Callout>
  );
}

const KIND_OPTIONS = [
  { value: "fact", label: "Fact", help: "Events and numbers: transactions, balances, responses." },
  { value: "dimension", label: "Dimension", help: "Who, what, where: describes the facts." },
  { value: "bridge", label: "Bridge", help: "Links one fact row to many rows of a dimension." },
] as const;

const KIND_LABELS: Record<DwTable["kind"], string> = {
  fact: "Fact",
  dimension: "Dimension",
  bridge: "Bridge",
  generated: "Generated",
};

type FactType = NonNullable<DwTable["fact_type"]>;
const FACT_TYPE_HELP: Record<FactType, string> = {
  transactional: "One row per event, such as a posted transaction.",
  periodic_snapshot: "One row per period, such as month-end balances.",
  accumulating_snapshot: "One row per process, updated as it moves on.",
  factless: "Records that something happened. No measures.",
};
const FACT_TYPE_OPTIONS = (Object.keys(FACT_TYPE_LABELS) as FactType[]).map((value) => ({
  value,
  label: FACT_TYPE_LABELS[value],
  help: FACT_TYPE_HELP[value],
}));

const HISTORY_OPTIONS = [
  { value: "0", label: "SCD 0 · Fixed", help: "Values never change once loaded." },
  { value: "1", label: "SCD 1 · Overwrite", help: "Keeps only the latest value." },
  { value: "2", label: "SCD 2 · Keep history", help: "A new version on each change." },
] as const;
type History = (typeof HISTORY_OPTIONS)[number]["value"];

/** A table's name, with its Layer in front. */
function TableNameField({ layer, defaultValue }: { layer: DwLayer; defaultValue?: string }) {
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor="dw-table-name" className="text-sm font-medium">
        Name
      </label>
      <div className="flex h-9 items-stretch rounded-md border border-control-edge bg-background focus-within:border-primary focus-within:outline-2 focus-within:outline-primary">
        <span className={cn(monoClasses, "flex items-center ps-2.5 text-sm text-subtle-foreground")}>
          {layer}.
        </span>
        <Input
          id="dw-table-name"
          name="name"
          required
          maxLength={128}
          autoComplete="off"
          spellCheck={false}
          defaultValue={defaultValue}
          placeholder="fact_loan_payments"
          className="h-full border-0 bg-transparent ps-0 font-mono focus-visible:outline-0"
        />
      </div>
      <span className={hintClasses}>
        Follows your naming rules, such as fact_ and dim_ at the start. A name that breaks a rule
        is saved with a warning.
      </span>
    </div>
  );
}

/** The fields a fact or a dimension adds to the table form. */
function KindFields({
  kind,
  table,
  factType,
  onFactType,
  history,
  onHistory,
}: {
  kind: DwTable["kind"];
  table?: DwTable;
  factType: FactType;
  onFactType: (value: FactType) => void;
  history: History;
  onHistory: (value: History) => void;
}) {
  if (kind === "fact") {
    return (
      <div className={panelClasses}>
        <label className={fieldLabelClasses}>
          Grain
          <Input
            name="grain"
            required
            maxLength={1000}
            placeholder="One row per…"
            defaultValue={table?.grain ?? ""}
          />
          <span className={hintClasses}>
            Exactly what one row is. Every measure and foreign key must fit it.
          </span>
        </label>
        <ChoiceCards
          name="fact_type"
          legend="Fact type"
          value={factType}
          options={FACT_TYPE_OPTIONS}
          onChange={onFactType}
        />
      </div>
    );
  }
  if (kind === "dimension") {
    return (
      <div className={panelClasses}>
        <ChoiceCards
          name="scd_type"
          legend="History"
          value={history}
          options={HISTORY_OPTIONS}
          onChange={onHistory}
        />
        {history === "2" && (
          <span className={hintClasses}>
            DAWAM adds the history columns: valid from, valid to, current flag and row hash.
          </span>
        )}
        <label className="flex cursor-pointer items-start gap-2 text-sm">
          <input
            type="checkbox"
            className={cn(checkClasses, "mt-0.5")}
            name="is_conformed"
            defaultChecked={table?.is_conformed ?? false}
          />
          <span className="flex flex-col">
            <span className="font-medium">Conformed dimension</span>
            <span className={hintClasses}>
              Shared by several facts. DAWAM also marks it once two or more tables reference it.
            </span>
          </span>
        </label>
      </div>
    );
  }
  return null;
}

/** Add a table (owners and editors). */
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
  const [factType, setFactType] = useState<FactType>("transactional");
  const [history, setHistory] = useState<History>("1");

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = event.currentTarget;
    const data = new FormData(form);
    const get = (name: string) => String(data.get(name) ?? "").trim();
    const body: CreateDwTableRequest = { layer, name: get("name"), kind };
    if (get("description")) {
      body.description = get("description");
    }
    if (kind === "fact") {
      body.grain = get("grain");
      body.fact_type = factType;
    }
    if (kind === "dimension") {
      body.scd_type = Number(history);
      if (data.get("is_conformed")) {
        body.is_conformed = true;
      }
    }
    create.mutate(body, {
      onSuccess: (table) => {
        form.reset();
        setKind("fact");
        setFactType("transactional");
        setHistory("1");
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
      title={`Add a table to ${LAYER_LABELS[layer]}`}
      description={`A fact, dimension or bridge of the ${LAYER_LABELS[layer]} layer.`}
    >
      <form className={formClasses} onSubmit={onSubmit} aria-label="Add table">
        <fieldset className="m-0 min-w-0 border-0 p-0">
          <legend className={legendClasses}>Kind</legend>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
            {KIND_OPTIONS.map((option) => (
              <label
                key={option.value}
                className="relative flex cursor-pointer flex-col gap-0.5 rounded-lg border border-border-strong bg-surface-raised py-2.5 ps-9 pe-3 text-sm hover:bg-muted has-checked:border-primary has-checked:bg-primary-subtle has-focus-visible:outline-2 has-focus-visible:outline-primary"
              >
                <input
                  type="radio"
                  name="kind"
                  value={option.value}
                  checked={kind === option.value}
                  onChange={() => setKind(option.value)}
                  className="absolute start-3 top-3 m-0 size-4 accent-primary focus-visible:outline-none"
                />
                <span className="font-medium">{option.label}</span>
                <span className="text-xs text-muted-foreground">{option.help}</span>
              </label>
            ))}
          </div>
        </fieldset>
        <TableNameField layer={layer} />
        <label className={fieldLabelClasses}>
          <span>
            Description
            <Optional />
          </span>
          <Textarea
            name="description"
            rows={2}
            maxLength={4000}
            placeholder="What one row holds, in the business's words."
          />
        </label>
        <KindFields
          kind={kind}
          factType={factType}
          onFactType={setFactType}
          history={history}
          onHistory={setHistory}
        />
        <InfoNote>
          DAWAM adds a dimension&apos;s surrogate key and the audit columns when you save. Add the
          other columns from the table&apos;s page.
        </InfoNote>
        {create.isError && <ErrorText>{create.error.message}</ErrorText>}
        <FormFooter>
          <DialogClose asChild>
            <Button type="button">Cancel</Button>
          </DialogClose>
          <Button type="submit" variant="primary" disabled={create.isPending}>
            Add table
          </Button>
        </FormFooter>
      </form>
    </FormDialog>
  );
}

/** Edit a table (owners and editors). */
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
  return (
    <FormDialog
      open={open}
      onOpenChange={onOpenChange}
      title={
        <>
          Edit{" "}
          <span className={monoClasses}>
            {table.layer}.{table.name}
          </span>
        </>
      }
      description={
        <>
          <Badge variant="accent">{KIND_LABELS[table.kind]}</Badge>
          <span>A table&apos;s kind cannot change.</span>
        </>
      }
    >
      {open && (
        <EditTableForm
          // A new version (saved, or reloaded) refills the inputs.
          key={`${table.id}-${table.version}`}
          workspaceId={workspaceId}
          table={table}
          onClose={() => onOpenChange(false)}
          reload={reload}
        />
      )}
    </FormDialog>
  );
}

function EditTableForm({
  workspaceId,
  table,
  onClose,
  reload,
}: {
  workspaceId: string;
  table: DwTable;
  onClose: () => void;
  reload: () => void;
}) {
  const update = useUpdateDwTable(workspaceId, table.id);
  const preview = usePreviewDwTableEdit(workspaceId, table.id);
  // What a rename does downstream, shown for confirming before it is saved.
  const [reached, setReached] = useState<{ items: DownstreamItem[]; save: () => void } | null>(
    null,
  );
  const conflict = update.error instanceof ApiError && update.error.code === "version_conflict";
  const [factType, setFactType] = useState<FactType>(table.fact_type ?? "transactional");
  const [history, setHistory] = useState<History>(String(table.scd_type ?? 1) as History);

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const get = (name: string) => String(data.get(name) ?? "");
    const save = () =>
      update.mutate(
        {
          version: table.version,
          name: get("name"),
          description: get("description"),
          ...(table.kind === "fact" ? { grain: get("grain"), fact_type: factType } : {}),
          ...(table.kind === "dimension"
            ? { scd_type: Number(history), is_conformed: data.get("is_conformed") !== null }
            : {}),
        },
        {
          onSuccess: () => {
            toast.success("Saved.");
            onClose();
          },
        },
      );
    if (get("name") === table.name) {
      save();
      return;
    }
    // A rename may reach what reads the table: confirm what it does first.
    preview.mutate(
      { name: get("name") },
      { onSuccess: (items) => (items.length > 0 ? setReached({ items, save }) : save()) },
    );
  }

  return (
    <form className={formClasses} onSubmit={onSubmit} aria-label={`Edit ${table.name}`}>
      <TableNameField layer={table.layer} defaultValue={table.name} />
      <label className={fieldLabelClasses}>
        <span>
          Description
          <Optional />
        </span>
        <Textarea
          name="description"
          rows={2}
          maxLength={4000}
          defaultValue={table.description}
          placeholder="What one row holds, in the business's words."
        />
      </label>
      <KindFields
        kind={table.kind}
        table={table}
        factType={factType}
        onFactType={setFactType}
        history={history}
        onHistory={setHistory}
      />
      <YourEditNote />
      {conflict ? (
        <div role="alert" className="flex flex-col items-start gap-2 text-sm text-danger-strong">
          <p>
            Someone else changed this table since you opened it. Reload it to see their changes,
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
      {preview.isError && <ErrorText>{preview.error.message}</ErrorText>}
      <FormFooter>
        <DialogClose asChild>
          <Button type="button">Cancel</Button>
        </DialogClose>
        <Button type="submit" variant="primary" disabled={update.isPending || preview.isPending}>
          Save
        </Button>
      </FormFooter>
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

type ColumnRole = DwColumn["role"];
type Badgeish = "pk" | "fk" | "neutral" | "outline";
/** The roles a member gives a column, as the grid shows them; DAWAM adds keys and audit. */
const ROLE_CHOICES: readonly {
  value: ColumnRole;
  label: string;
  variant: Badgeish;
  help: string;
  factOnly?: boolean;
}[] = [
  {
    value: "nk",
    label: "Natural key",
    variant: "pk",
    help: "The business key from the source, such as account_no.",
  },
  { value: "fk", label: "Foreign key", variant: "fk", help: "Points to a dimension." },
  {
    value: "measure",
    label: "Measure",
    variant: "neutral",
    help: "A number to add up or average, such as amount.",
    factOnly: true,
  },
  {
    value: "attribute",
    label: "Attribute",
    variant: "neutral",
    help: "Describes the row, such as status or city.",
  },
  {
    value: "degenerate_dimension",
    label: "Degenerate dim.",
    variant: "neutral",
    help: "An identifier with no dimension of its own, such as an order number.",
    factOnly: true,
  },
];
const OTHER_ROLES: Partial<Record<ColumnRole, string>> = {
  sk: "Surrogate key",
  audit: "Audit",
};

type Additivity = NonNullable<DwColumn["additivity"]>;
const ADDITIVITY_HELP: Record<Additivity, string> = {
  additive: "Sums across everything, such as amount.",
  semi_additive: "Sums across some things but not time, such as a balance.",
  non_additive: "Never summed, such as a rate.",
};
const ADDITIVITY_OPTIONS = (Object.keys(ADDITIVITY_LABELS) as Additivity[]).map((value) => ({
  value,
  label: ADDITIVITY_LABELS[value],
  help: ADDITIVITY_HELP[value],
}));

/**
 * The column form's fields, for Add column and Edit column: name, type, role and what the
 * role needs. The caller reads them with `readColumn`.
 */
function ColumnFields({
  table,
  column,
  references,
  role,
  onRole,
  additivity,
  onAdditivity,
}: {
  table: DwTable;
  column?: DwColumn;
  references: Reference[];
  role: ColumnRole;
  onRole: (role: ColumnRole) => void;
  additivity: Additivity;
  onAdditivity: (value: Additivity) => void;
}) {
  const [dataType, setDataType] = useState<string>(column?.data_type.type ?? "string");
  const choices = ROLE_CHOICES.filter((r) => !r.factOnly || table.kind === "fact");
  const roles = choices.some((r) => r.value === role)
    ? choices
    : [
        ...choices,
        {
          value: role,
          label: OTHER_ROLES[role] ?? role.replaceAll("_", " "),
          variant: "outline" as const,
          help: "DAWAM usually adds this kind of column.",
        },
      ];
  const help = roles.find((r) => r.value === role)?.help;
  return (
    <>
      <label className={fieldLabelClasses}>
        Name
        <Input
          name="name"
          required
          maxLength={128}
          autoComplete="off"
          spellCheck={false}
          defaultValue={column?.name}
          placeholder="loan_amount"
          className="font-mono"
        />
      </label>
      <fieldset className="m-0 flex min-w-0 flex-col gap-2 border-0 p-0">
        <legend className={legendClasses}>Type</legend>
        <DataTypeFields
          type={dataType}
          onTypeChange={setDataType}
          initial={column?.data_type}
          inline
        />
        <label className="flex cursor-pointer items-center gap-2 text-sm">
          <input
            type="checkbox"
            className={checkClasses}
            name="is_nullable"
            defaultChecked={column?.is_nullable ?? true}
          />
          Can be empty
        </label>
      </fieldset>
      <fieldset className="m-0 flex min-w-0 flex-col gap-2 border-0 p-0">
        <legend className={legendClasses}>Role</legend>
        <div className="flex flex-wrap gap-1.5">
          {roles.map((r) => (
            <label
              key={r.value}
              className="inline-flex h-8 cursor-pointer items-center gap-1.5 rounded-md border border-border-strong bg-surface-raised ps-2 pe-2.5 hover:bg-muted has-checked:border-primary has-checked:bg-primary-subtle has-focus-visible:outline-2 has-focus-visible:outline-primary"
            >
              <input
                type="radio"
                name="role"
                value={r.value}
                checked={role === r.value}
                onChange={() => onRole(r.value)}
                className="m-0 size-4 accent-primary focus-visible:outline-none"
              />
              <Badge variant={r.variant}>{r.label}</Badge>
            </label>
          ))}
        </div>
        {help && <span className={hintClasses}>{help}</span>}
      </fieldset>
      {role === "measure" && (
        <div className={panelClasses}>
          <ChoiceCards
            name="additivity"
            legend="Additivity"
            value={additivity}
            options={ADDITIVITY_OPTIONS}
            onChange={onAdditivity}
          />
        </div>
      )}
      {role === "fk" && (
        <div className={panelClasses}>
          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className={fieldLabelClasses}>
              References
              <NativeSelect
                name="references_table_id"
                required
                defaultValue={column?.references_table_id ?? ""}
                className="font-mono"
              >
                <option value="" disabled>
                  Choose a dimension…
                </option>
                {references.map((r) => (
                  <option key={r.id} value={r.id}>
                    {r.layer}.{r.name}
                  </option>
                ))}
              </NativeSelect>
            </label>
            <label className={fieldLabelClasses}>
              <span>
                Role name
                <Optional />
              </span>
              <Input
                name="role_name"
                maxLength={128}
                placeholder="order_date"
                defaultValue={column?.role_name ?? ""}
                className="font-mono"
              />
            </label>
          </div>
          <span className={hintClasses}>
            {table.layer === "mart"
              ? "A Mart table points to Core's dimensions; it never copies them."
              : "Give a role name when the fact uses one dimension twice, such as an opened and a resolved date."}
            {table.layer === "core" &&
              table.kind === "fact" &&
              " The lookup that fills it is set in Core › Mappings."}
          </span>
        </div>
      )}
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
        <label className={fieldLabelClasses}>
          <span>
            Semantic type
            <Optional />
          </span>
          <Input
            name="semantic_type"
            maxLength={64}
            placeholder="amount, quantity…"
            defaultValue={column?.semantic_type ?? ""}
          />
        </label>
        <label className={fieldLabelClasses}>
          <span>
            Description
            <Optional />
          </span>
          <Input name="description" maxLength={4000} defaultValue={column?.description ?? ""} />
        </label>
      </div>
    </>
  );
}

/** What the column form holds, every field (the caller keeps only what it sends). */
function readColumn(data: FormData, role: ColumnRole, additivity: Additivity) {
  const get = (name: string) => String(data.get(name) ?? "").trim();
  return {
    name: get("name"),
    data_type: readDataType(data, get("data_type")),
    role,
    is_nullable: data.get("is_nullable") !== null,
    additivity: role === "measure" ? additivity : null,
    references_table_id: role === "fk" ? get("references_table_id") || null : null,
    role_name: role === "fk" ? get("role_name") || null : null,
    semantic_type: get("semantic_type") || null,
    description: get("description"),
  };
}

/** Add a column (owners and editors). */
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
  return (
    <FormDialog
      open={open}
      onOpenChange={onOpenChange}
      title="Add a column"
      description={
        <span className={monoClasses}>
          {table.layer}.{table.name}
        </span>
      }
    >
      {open && (
        <AddColumnForm
          workspaceId={workspaceId}
          table={table}
          references={references}
          onClose={() => onOpenChange(false)}
        />
      )}
    </FormDialog>
  );
}

function AddColumnForm({
  workspaceId,
  table,
  references,
  onClose,
}: {
  workspaceId: string;
  table: DwTable;
  references: Reference[];
  onClose: () => void;
}) {
  const create = useCreateDwColumn(workspaceId, table.id);
  const [role, setRole] = useState<ColumnRole>("attribute");
  const [additivity, setAdditivity] = useState<Additivity>("additive");

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const read = readColumn(new FormData(event.currentTarget), role, additivity);
    const body: CreateDwColumnRequest = {
      name: read.name,
      data_type: read.data_type,
      role: read.role as CreateDwColumnRequest["role"],
      is_nullable: read.is_nullable,
    };
    if (read.additivity) {
      body.additivity = read.additivity;
    }
    if (read.role === "fk") {
      body.references_table_id = read.references_table_id;
      if (read.role_name) {
        body.role_name = read.role_name;
      }
    }
    if (read.semantic_type) {
      body.semantic_type = read.semantic_type;
    }
    if (read.description) {
      body.description = read.description;
    }
    create.mutate(body, { onSuccess: onClose });
  }

  return (
    <form className={formClasses} onSubmit={onSubmit} aria-label="Add column">
      <ColumnFields
        table={table}
        references={references}
        role={role}
        onRole={setRole}
        additivity={additivity}
        onAdditivity={setAdditivity}
      />
      {create.isError && <ErrorText>{create.error.message}</ErrorText>}
      <FormFooter>
        <DialogClose asChild>
          <Button type="button">Cancel</Button>
        </DialogClose>
        <Button type="submit" variant="primary" disabled={create.isPending}>
          Add column
        </Button>
      </FormFooter>
    </form>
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
      description={
        column ? (
          <span className={monoClasses}>
            {table.layer}.{table.name}.{column.name}
          </span>
        ) : undefined
      }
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
  const preview = usePreviewDwColumnEdit(workspaceId, table.id);
  // What a rename, retype or nullability change does downstream, shown for confirming first.
  const [reached, setReached] = useState<{ items: DownstreamItem[]; save: () => void } | null>(
    null,
  );
  const conflict = update.error instanceof ApiError && update.error.code === "version_conflict";
  const [role, setRole] = useState<ColumnRole>(column.role);
  const [additivity, setAdditivity] = useState<Additivity>(column.additivity ?? "additive");
  const [confirming, setConfirming] = useState(false);
  // The delete confirm lists what it changes downstream, and every index that uses the
  // column (deleted with it).
  const using = (table.indexes ?? []).filter((i) => i.columns.some((c) => c.id === column.id));
  const deleteColumn = () =>
    remove.mutate(column.id, {
      onSuccess: () => {
        setConfirming(false);
        onClose();
      },
    });

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const read = readColumn(new FormData(event.currentTarget), role, additivity);
    const body: UpdateDwColumnRequest = { version: column.version };
    if (read.name !== column.name) {
      body.name = read.name;
    }
    if (!sameType(read.data_type, column.data_type)) {
      body.data_type = read.data_type;
    }
    if (read.role !== column.role) {
      body.role = read.role as UpdateDwColumnRequest["role"];
    }
    if (read.is_nullable !== column.is_nullable) {
      body.is_nullable = read.is_nullable;
    }
    if (read.role === "measure" && read.additivity !== (column.additivity ?? null)) {
      body.additivity = read.additivity;
    }
    if (read.role === "fk") {
      if (read.references_table_id !== (column.references_table_id ?? null)) {
        body.references_table_id = read.references_table_id;
      }
      if (read.role_name !== (column.role_name ?? null)) {
        body.role_name = read.role_name;
      }
    }
    if (read.semantic_type !== (column.semantic_type ?? null)) {
      body.semantic_type = read.semantic_type;
    }
    if (read.description !== (column.description ?? "")) {
      body.description = read.description;
    }
    if (Object.keys(body).length === 1) {
      onClose();
      return;
    }
    const save = () =>
      update.mutate(
        { columnId: column.id, body },
        {
          onSuccess: () => {
            toast.success("Saved.");
            onClose();
          },
        },
      );
    if (body.name === undefined && body.data_type === undefined && body.is_nullable === undefined) {
      save();
      return;
    }
    preview.mutate(
      {
        columnId: column.id,
        body: { name: body.name, data_type: body.data_type, is_nullable: body.is_nullable },
      },
      { onSuccess: (items) => (items.length > 0 ? setReached({ items, save }) : save()) },
    );
  }

  return (
    <form className={formClasses} onSubmit={onSubmit} aria-label={`Edit ${column.name}`}>
      <ColumnFields
        table={table}
        column={column}
        references={references}
        role={role}
        onRole={setRole}
        additivity={additivity}
        onAdditivity={setAdditivity}
      />
      <YourEditNote />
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
      {preview.isError && <ErrorText>{preview.error.message}</ErrorText>}
      {remove.isError && <ErrorText>{remove.error.message}</ErrorText>}
      <FormFooter>
        <Button
          type="button"
          variant="ghost"
          className="me-auto text-danger-strong hover:text-danger-strong"
          disabled={remove.isPending}
          onClick={() => setConfirming(true)}
        >
          <Trash2 aria-hidden />
          Delete column
        </Button>
        <DialogClose asChild>
          <Button type="button">Cancel</Button>
        </DialogClose>
        <Button type="submit" variant="primary" disabled={update.isPending || preview.isPending}>
          Save
        </Button>
      </FormFooter>
      <EditImpactConfirm
        items={reached?.items ?? null}
        pending={update.isPending}
        error={update.isError ? update.error.message : null}
        onCancel={() => setReached(null)}
        onConfirm={() => reached?.save()}
      />
      <Dialog open={confirming} onOpenChange={setConfirming}>
        <DialogContent className="w-[min(600px,calc(100%-2rem))]">
          <DialogHeader>
            <DialogTitle>
              Delete{" "}
              <span className={monoClasses}>
                {table.layer}.{table.name}.{column.name}
              </span>
              ?
            </DialogTitle>
            <DialogDescription className="sr-only">
              What deleting the column changes
            </DialogDescription>
          </DialogHeader>
          <DeleteImpact
            workspaceId={workspaceId}
            tableId={table.id}
            columnId={column.id}
            open={confirming}
          />
          {using.length > 0 && (
            <>
              <p className="m-0 text-sm text-muted-foreground">
                These indexes use it, so they are deleted too:
              </p>
              <ul
                aria-label="Indexes deleted with it"
                className="m-0 flex flex-col gap-1 ps-5 text-sm"
              >
                {using.map((i) => (
                  <li key={i.id} className={cn(monoClasses, "break-all")}>
                    {i.name}
                  </li>
                ))}
              </ul>
            </>
          )}
          {remove.isError && <ErrorText>{remove.error.message}</ErrorText>}
          <DialogFooter>
            <DialogClose asChild>
              <Button type="button">Cancel</Button>
            </DialogClose>
            <Button
              type="button"
              variant="destructive"
              disabled={remove.isPending}
              onClick={deleteColumn}
            >
              {using.length > 0
                ? `Delete column and ${using.length} ${using.length === 1 ? "index" : "indexes"}`
                : "Delete column"}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </form>
  );
}

/** Delete a table (owners only, as today): a later run may suggest it again once it is purged. */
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
      <DialogContent className="w-[min(600px,calc(100%-2rem))]">
        <DialogHeader>
          <DialogTitle>
            Delete{" "}
            <span className={monoClasses}>
              {table.layer}.{table.name}
            </span>
            ?
          </DialogTitle>
          <DialogDescription>
            It goes to Deleted items. Once it is deleted permanently, a later run may suggest it again.
          </DialogDescription>
        </DialogHeader>
        <DeleteImpact workspaceId={workspaceId} tableId={table.id} columnId={null} open={open} />
        {remove.isError && <ErrorText>{remove.error.message}</ErrorText>}
        <DialogFooter>
          <DialogClose asChild>
            <Button type="button">Cancel</Button>
          </DialogClose>
          <Button
            type="button"
            variant="destructive"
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

/**
 * Add an index (`index` null) or edit one: the table's columns in order, named by DAWAM. A
 * change is the member's edit; a later run may suggest a deleted index again.
 */
export function IndexDialog({
  workspaceId,
  table,
  platform,
  index,
  open,
  onOpenChange,
  reload,
}: {
  workspaceId: string;
  table: DwTable;
  platform: string;
  index: DwIndex | null;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  reload: () => void;
}) {
  return (
    <FormDialog
      open={open}
      onOpenChange={onOpenChange}
      title={index ? "Edit index" : "Add an index"}
      description={
        <span className={monoClasses}>
          {table.layer}.{table.name}
        </span>
      }
    >
      {open && (
        <IndexForm
          // A new version (saved, or reloaded) refills the form.
          key={index ? `${index.id}-${index.version}` : "new"}
          workspaceId={workspaceId}
          table={table}
          platform={platform}
          index={index}
          onClose={() => onOpenChange(false)}
          reload={reload}
        />
      )}
    </FormDialog>
  );
}

function IndexForm({
  workspaceId,
  table,
  platform,
  index,
  onClose,
  reload,
}: {
  workspaceId: string;
  table: DwTable;
  platform: string;
  index: DwIndex | null;
  onClose: () => void;
  reload: () => void;
}) {
  const create = useCreateDwIndex(workspaceId, table.id);
  const update = useUpdateDwIndex(workspaceId, table.id);
  const remove = useDeleteDwIndex(workspaceId, table.id);
  const [chosen, setChosen] = useState<string[]>(index ? index.columns.map((c) => c.id) : []);
  const [pick, setPick] = useState("");
  const save = index ? update : create;
  const conflict = update.error instanceof ApiError && update.error.code === "version_conflict";
  const byId = new Map(table.columns.map((c) => [c.id, c]));
  const free = table.columns.filter((c) => !chosen.includes(c.id));
  const names = chosen.map((id) => byId.get(id)?.name ?? "");
  const unchanged = index !== null && chosen.join(",") === index.columns.map((c) => c.id).join(",");
  const preview =
    chosen.length === 0
      ? `ix_${table.name}_…`
      : unchanged
        ? index.name
        : (indexName(platform, table.name, names) ?? `ix_${table.name}_… (shortened on save)`);

  const changed = () => {
    create.reset();
    update.reset();
  };
  const move = (at: number, by: number) => {
    const next = [...chosen];
    const [moved] = next.splice(at, 1) as [string];
    next.splice(at + by, 0, moved);
    setChosen(next);
    changed();
  };

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (chosen.length === 0) {
      return;
    }
    if (unchanged) {
      onClose();
      return;
    }
    const done = {
      onSuccess: () => {
        toast.success("Saved.");
        onClose();
      },
    };
    if (index) {
      update.mutate({ indexId: index.id, version: index.version, columns: chosen }, done);
    } else {
      create.mutate(chosen, done);
    }
  }

  return (
    <form
      className={formClasses}
      onSubmit={onSubmit}
      aria-label={index ? `Edit ${index.name}` : "Add an index"}
    >
      <fieldset className="m-0 flex min-w-0 flex-col gap-2 border-0 p-0">
        <legend className={legendClasses}>Columns, in order</legend>
        <ol
          aria-label="Index columns"
          className="m-0 flex list-none flex-col overflow-hidden rounded-lg border border-border-strong bg-surface-raised p-0"
        >
          {chosen.length === 0 ? (
            <li className="p-3 text-sm text-subtle-foreground">
              No column yet. Add the one queries filter on most first.
            </li>
          ) : (
            chosen.map((id, at) => {
              const column = byId.get(id);
              return (
                <li
                  key={id}
                  className="flex items-center gap-2 border-t border-muted py-1.5 ps-3 pe-1.5 text-sm first:border-t-0"
                >
                  <span className="w-4 text-subtle-foreground tabular-nums">{at + 1}</span>
                  <span className={cn(monoClasses, "min-w-0 flex-1 break-all")}>
                    {column?.name}
                  </span>
                  <span className={cn(monoClasses, "text-xs text-subtle-foreground")}>
                    {column ? typeText(column.data_type) : ""}
                  </span>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={`Move ${column?.name} up`}
                    disabled={at === 0}
                    onClick={() => move(at, -1)}
                  >
                    <ArrowUp aria-hidden />
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={`Move ${column?.name} down`}
                    disabled={at === chosen.length - 1}
                    onClick={() => move(at, 1)}
                  >
                    <ArrowDown aria-hidden />
                  </Button>
                  <Button
                    type="button"
                    variant="ghost"
                    size="icon"
                    aria-label={`Remove ${column?.name}`}
                    onClick={() => {
                      setChosen(chosen.filter((c) => c !== id));
                      changed();
                    }}
                  >
                    <X aria-hidden />
                  </Button>
                </li>
              );
            })
          )}
        </ol>
        <div className="flex gap-2">
          <NativeSelect
            aria-label="Column to add"
            value={pick}
            onChange={(event) => setPick(event.target.value)}
            className="font-mono"
          >
            <option value="">Add a column…</option>
            {free.map((c) => (
              <option key={c.id} value={c.id}>
                {c.name}
              </option>
            ))}
          </NativeSelect>
          <Button
            type="button"
            disabled={pick === ""}
            onClick={() => {
              setChosen([...chosen, pick]);
              setPick("");
              changed();
            }}
          >
            <Plus aria-hidden />
            Add
          </Button>
        </div>
        <span className={hintClasses}>
          Order matters: an index helps queries that filter on its first column, or on its first
          few together.
        </span>
      </fieldset>
      <div className={fieldLabelClasses}>
        Name
        <div className="flex flex-col gap-0.5 rounded-lg border border-dashed border-border-strong px-3 py-2 font-normal">
          <span className={cn(monoClasses, "break-all text-foreground")}>
            {preview}
          </span>
          <span className={hintClasses}>
            Named by DAWAM from the table and its columns, following your naming rules.
          </span>
        </div>
      </div>
      {index && (
        <Callout
          icon={<UserRound aria-hidden />}
          className="bg-primary-subtle text-foreground [&>svg]:text-primary"
        >
          <p className="m-0 text-xs">
            What you change here is marked as your edit. A later run never changes or removes an
            index, but it may suggest one you delete again.
          </p>
        </Callout>
      )}
      {conflict ? (
        <div role="alert" className="flex flex-col items-start gap-2 text-sm text-danger-strong">
          <p>
            Someone else changed this index since you opened it. Reload it to see their changes,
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
        save.isError && <ErrorText>{save.error.message}</ErrorText>
      )}
      {remove.isError && <ErrorText>{remove.error.message}</ErrorText>}
      <FormFooter>
        {index && (
          <Button
            type="button"
            variant="ghost"
            className="me-auto text-danger-strong hover:text-danger-strong"
            disabled={remove.isPending}
            onClick={() => remove.mutate(index.id, { onSuccess: onClose })}
          >
            <Trash2 aria-hidden />
            Delete index
          </Button>
        )}
        <DialogClose asChild>
          <Button type="button">Cancel</Button>
        </DialogClose>
        <Button type="submit" variant="primary" disabled={chosen.length === 0 || save.isPending}>
          {index ? "Save" : "Add index"}
        </Button>
      </FormFooter>
    </form>
  );
}
