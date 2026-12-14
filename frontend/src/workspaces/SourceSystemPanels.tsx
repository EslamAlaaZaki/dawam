"use client";

import { Link2, Lock, MoreHorizontal, Pencil, Plug, Plus, ShieldAlert, Table2, Trash2, Waves } from "lucide-react";
import { useState } from "react";

import { ApiError } from "../api/client";
import { useDeleteSourceSystem } from "../api/deletions";
import {
  useCreateSourceSystem,
  useUpdateSourceSystem,
  type SourceSystem,
} from "../api/systems";
import { allows, type Workspace } from "../api/workspaces";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { EntityFormDialog } from "../components/entity/EntityFormDialog";
import { EntityRowMenu, EntityTable, type EntityColumn } from "../components/entity/EntityTable";
import { Button } from "../components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu";
import { Input } from "../components/ui/input";
import { toast } from "../components/ui/sonner";
import { Textarea } from "../components/ui/textarea";
import {
  ErrorText,
  Hint,
  labelClasses,
  monoClasses,
} from "./parts";

import {
  CURRENT_RELATIONSHIPS, PII, PROFILING, ReviewCount, SOURCE_SCHEMA, SourceSummaries, sourceAttention,
  sourceDestination, toReview,
} from "./sourceSummaryParts";
import {
  Bar, Big, NeedsAttention, NumberCard, Section, SummaryGrid, SummaryLink, SummaryTitle,
  countText, summaryNoteClasses,
} from "./summaryParts";

const CODE_HINT =
  "Lowercase letters, digits and underscores, starting with a letter (e.g. cbs). It is used in generated names.";

const CONFLICT_MESSAGE =
  "Someone else changed this Source System since you opened it. The latest version is loaded: check your edits, then save again.";

interface Fields {
  name: string;
  code: string;
  description: string;
  business_owner: string;
  technical_owner: string;
}

function readFields(data: FormData): Fields {
  const get = (name: string) => String(data.get(name) ?? "");
  return {
    name: get("name"),
    code: get("code").trim(),
    description: get("description"),
    business_owner: get("business_owner"),
    technical_owner: get("technical_owner"),
  };
}

function DetailFields({
  initial,
  codeEditable,
  codeLocked = false,
}: {
  initial?: SourceSystem;
  codeEditable: boolean;
  /** Staging Tables are named after the code: it cannot change any more. */
  codeLocked?: boolean;
}) {
  return (
    <>
      <label className={labelClasses}>
        Name
        <Input
          name="name"
          required
          maxLength={200}
          defaultValue={initial?.name}
        />
      </label>
      <label className={labelClasses}>
        System Code
        <span className="relative">
          <Input
            name="code"
            required
            maxLength={24}
            autoComplete="off"
            defaultValue={initial?.code}
            readOnly={!codeEditable || codeLocked}
            aria-describedby="system-code-hint"
            className={`${monoClasses} read-only:bg-muted read-only:text-muted-foreground ${codeLocked ? "pr-9" : ""}`}
          />
          {codeLocked && (
            <Lock
              aria-hidden="true"
              className="pointer-events-none absolute right-2.5 top-1/2 size-4 -translate-y-1/2 text-muted-foreground"
            />
          )}
        </span>
      </label>
      <Hint id="system-code-hint">
        {codeLocked ? (
          <>
            Locked: Staging tables are named after it (
            <span className={monoClasses}>stg_{initial?.code}_…</span>). It can be
            changed only until Staging is generated, by an owner.
          </>
        ) : codeEditable ? (
          CODE_HINT
        ) : (
          "Only an owner can change the System Code."
        )}
      </Hint>
      <label className={labelClasses}>
        Description
        <Textarea
          name="description"
          rows={3}
          maxLength={4000}
          defaultValue={initial?.description}
        />
      </label>
      <label className={labelClasses}>
        Business owner
        <Input
          name="business_owner"
          maxLength={200}
          defaultValue={initial?.business_owner}
        />
      </label>
      <label className={labelClasses}>
        Technical owner
        <Input
          name="technical_owner"
          maxLength={200}
          defaultValue={initial?.technical_owner}
        />
      </label>
    </>
  );
}

/**
 * The Systems folder: every Source System, and for owners and editors a popup to add
 * one. `onOpen` selects a system's folder; `reload` refetches the systems.
 */
export function SystemsPanel({
  workspace,
  systems,
  onOpen,
  onOpenFolder,
  reload,
}: {
  workspace: Workspace;
  systems: readonly SourceSystem[];
  onOpen: (system: SourceSystem) => void;
  onOpenFolder: (folder: string, tab?: string) => void;
  reload: () => void;
}) {
  const [adding, setAdding] = useState(false);
  const canCreate = allows(workspace, "source_system.create");
  const canAct =
    allows(workspace, "source_system.edit") || allows(workspace, "objects.delete");
  const addButton = canCreate ? (
    <Button variant="primary" onClick={() => setAdding(true)}>
      <Plus aria-hidden />
      Add Source System
    </Button>
  ) : null;
  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-6">
      <SummaryTitle
        title="Systems"
        description="The applications this Workspace reads from. Each opens its own folder."
        actions={addButton}
      />
      <SourceSummaries key={workspace.id} workspaceId={workspace.id} systems={systems}>
        {(summaries) => {
          const rows = systems.map((system, index) => ({ system, ...summaries[index] }));
          const known = rows.filter(({ summary }) => summary?.has_snapshot);
          const without = rows.filter(({ summary }) => summary?.has_snapshot === false).length;
          const pending = rows.some(({ summary, error }) => !summary && !error);
          const error = rows.find(({ error }) => error)?.error;
          const complete = known.length + without === rows.length;
          const total = known.reduce((sum, row) => sum + (row.summary?.table_count ?? 0), 0);
          const documented = known.reduce((sum, row) => sum + (row.summary?.documented_tables ?? 0), 0);
          const profiled = known.reduce((sum, row) => sum + (row.summary?.profiled_tables ?? 0), 0);
          const relationships = known.reduce((sum, row) => sum + (row.summary?.relationships_to_review ?? 0), 0);
          const relationshipsFound = known.reduce((sum, row) => sum + (row.summary?.relationships_found ?? 0), 0);
          const relationshipsReviewed = known.reduce((sum, row) => sum + (row.summary?.relationships_accepted ?? 0), 0);
          const pii = known.reduce((sum, row) => sum + (row.summary?.pii_to_review ?? 0), 0);
          const piiFound = known.reduce((sum, row) => sum + (row.summary?.pii_found ?? 0), 0);
          const piiReviewed = known.reduce((sum, row) => sum + (row.summary?.pii_accepted ?? 0), 0);
          const percentage = (count: number) => total === 0 ? 0 : Math.round((100 * count) / total);
          const systemsLink = { folder: "systems", label: "Systems", onOpen: () => onOpenFolder("systems") };
          const firstSnapshotSystem = known[0]?.system;
          const firstSystem = firstSnapshotSystem ?? systems[0];
          const relationshipSystem = known.find(({ summary }) => (summary?.relationships_to_review ?? 0) > 0)?.system ?? firstSnapshotSystem;
          const piiSystem = known.find(({ summary }) => (summary?.pii_to_review ?? 0) > 0)?.system ?? firstSnapshotSystem;
          const columns: EntityColumn<(typeof rows)[number]>[] = [
            {
              header: "Name",
              cell: ({ system }) => (
                <SummaryLink
                  to={{ folder: `systems/${system.id}`, label: system.name, onOpen: () => onOpen(system) }}
                  className="font-medium text-foreground hover:text-primary hover:underline"
                >
                  {system.name}
                </SummaryLink>
              ),
            },
            { header: "System Code", className: monoClasses, cell: ({ system }) => system.code },
            { header: "Business owner", cell: ({ system }) => system.business_owner || "—" },
            { header: "Technical owner", cell: ({ system }) => system.technical_owner || "—" },
            {
              header: "Tables", className: "text-end",
              cell: ({ summary }) => summary?.has_snapshot ? countText(summary.table_count) : "—",
            },
            {
              header: "Profiled", className: "text-end",
              cell: ({ summary }) => summary?.has_snapshot ? `${summary.profiled_pct}%` : "—",
            },
            {
              header: "To review", className: "text-end",
              cell: ({ summary }) => summary?.has_snapshot ? <ReviewCount count={toReview(summary)} /> : "—",
            },
          ];
          return (
            <>
              <SummaryGrid columns={5}>
                <NumberCard title="Source Systems" icon={Plug} to={systemsLink}>
                  <Big value={systems.length} unit="Source Systems" />
                  {complete && <span className={summaryNoteClasses}>{countText(known.length)} with a schema snapshot · {countText(without)} without</span>}
                </NumberCard>
                <NumberCard title="Source tables" icon={Table2} to={firstSystem ? sourceDestination(firstSystem, SOURCE_SCHEMA, onOpenFolder) : systemsLink}>
                  <Big value={complete ? total : "—"} unit="tables and views" />
                  {complete && <>
                    <Bar percent={percentage(documented)} />
                    <span className={summaryNoteClasses}>{countText(documented)} of {countText(total)} documented</span>
                  </>}
                </NumberCard>
                <NumberCard title="Profiled" icon={Waves} to={firstSystem ? sourceDestination(firstSystem, PROFILING, onOpenFolder) : systemsLink}>
                  <Big value={complete ? `${percentage(profiled)}%` : "—"} />
                  {complete && <>
                    <Bar percent={percentage(profiled)} />
                    <span className={summaryNoteClasses}>{countText(profiled)} of {countText(total)} tables</span>
                  </>}
                </NumberCard>
                <NumberCard title="Relationships" icon={Link2} to={relationshipSystem ? sourceDestination(relationshipSystem, CURRENT_RELATIONSHIPS, onOpenFolder) : systemsLink}>
                  <Big value={complete ? relationships : "—"} unit="to review" />
                  {complete && <span className={summaryNoteClasses}>{countText(relationshipsFound)} found · {countText(relationshipsReviewed)} reviewed</span>}
                </NumberCard>
                <NumberCard title="PII" icon={ShieldAlert} to={piiSystem ? sourceDestination(piiSystem, PII, onOpenFolder) : systemsLink}>
                  <Big value={complete ? pii : "—"} unit="to review" />
                  {complete && <span className={summaryNoteClasses}>{countText(piiFound)} found · {countText(piiReviewed)} reviewed</span>}
                </NumberCard>
              </SummaryGrid>
              <Section id="systems-title" title="Source Systems">
                <EntityTable
                  rows={rows}
                  rowKey={({ system }) => system.id}
                  rowLabel={({ system }) => system.name}
                  columns={columns}
                  actions={canAct ? ({ system }) => (
                    <SystemActions workspace={workspace} system={system} reload={reload} rowMenu />
                  ) : undefined}
                  emptyMessage="No Source Systems yet. Each Source System you add will get its own folder here."
                />
                {error && <ErrorText>Could not load the source summaries: {error.message}</ErrorText>}
                {!canCreate && <Hint>Only owners and editors can add Source Systems.</Hint>}
              </Section>
              <NeedsAttention
                items={rows.flatMap(({ system, summary }) => sourceAttention(system, summary, onOpenFolder, "systems"))}
                pending={pending}
              />
            </>
          );
        }}
      </SourceSummaries>
      {canCreate && (
        <AddSystemDialog
          workspaceId={workspace.id}
          open={adding}
          onOpenChange={setAdding}
          onAdded={onOpen}
        />
      )}
    </section>
  );
}

function AddSystemDialog({
  workspaceId,
  open,
  onOpenChange,
  onAdded,
}: {
  workspaceId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onAdded: (system: SourceSystem) => void;
}) {
  const create = useCreateSourceSystem(workspaceId);

  return (
    <EntityFormDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) create.reset();
        onOpenChange(next);
      }}
      title="Add Source System"
      description="Each Source System gets its own folder in the Workspace."
      submitLabel="Add Source System"
      onSubmit={(form) =>
        create.mutate(readFields(form), {
          onSuccess: (system) => {
            onOpenChange(false);
            onAdded(system);
          },
        })
      }
      pending={create.isPending}
      error={create.error}
    >
      <DetailFields codeEditable />
    </EntityFormDialog>
  );
}

/**
 * What the member's role lets them do to one Source System: edit it (owners and editors,
 * but only owners change the System Code) and delete it (owners; a soft delete).
 */
export function SystemActions({
  workspace,
  system,
  reload,
  rowMenu = false,
}: {
  workspace: Workspace;
  system: SourceSystem;
  reload: () => void;
  /** Use a single actions menu in the Systems table. */
  rowMenu?: boolean;
}) {
  const [editing, setEditing] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const remove = useDeleteSourceSystem(workspace.id, system.id);

  return (
    <>
      {rowMenu ? (
        <div className="flex justify-end">
          <EntityRowMenu
            name={system.name}
            items={[
              allows(workspace, "source_system.edit") && {
                label: "Edit", icon: Pencil, opensDialog: true, onSelect: () => setEditing(true),
              },
              allows(workspace, "objects.delete") && {
                label: "Delete", icon: Trash2, danger: true, opensDialog: true, onSelect: () => setDeleting(true),
              },
            ]}
          />
        </div>
      ) : (
        <div className="flex items-center gap-2">
          {allows(workspace, "source_system.edit") && (
            <Button onClick={() => setEditing(true)}>
              <Pencil aria-hidden />
              Edit
            </Button>
          )}
          {allows(workspace, "objects.delete") && (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button size="icon" aria-label="More actions">
                  <MoreHorizontal aria-hidden />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem
                  variant="danger"
                  onSelect={() => setDeleting(true)}
                >
                  Delete source system
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          )}
        </div>
      )}
      <EditSystemDialog
        workspace={workspace}
        system={system}
        reload={reload}
        open={editing}
        onOpenChange={setEditing}
      />
      <ConfirmDialog
        open={deleting}
        onOpenChange={(next) => {
          if (!next) remove.reset();
          setDeleting(next);
        }}
        title={`Delete ${system.name}?`}
        description="It moves to the deleted list, where an owner can purge it for good."
        confirmLabel="Delete Source System"
        pending={remove.isPending}
        error={remove.error}
        onConfirm={() =>
          remove.mutate(undefined, { onSuccess: () => setDeleting(false) })
        }
      />
    </>
  );
}

function EditSystemDialog({
  workspace,
  system,
  reload,
  open,
  onOpenChange,
}: {
  workspace: Workspace;
  system: SourceSystem;
  reload: () => void;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const update = useUpdateSourceSystem(workspace.id, system.id);
  const conflict =
    update.error instanceof ApiError && update.error.code === "version_conflict";

  return (
    <EntityFormDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) update.reset();
        onOpenChange(next);
      }}
      title="Edit Source System"
      description={system.name}
      submitLabel="Save"
      onSubmit={(form) =>
        update.mutate(
          {
            version: system.version,
            ...readFields(form),
          },
          {
            onSuccess: () => {
              toast.success("Saved.");
              onOpenChange(false);
            },
            // The newer version loads, so saving again works.
            onError: (error) => {
              if (error instanceof ApiError && error.code === "version_conflict") {
                reload();
              }
            },
          },
        )
      }
      pending={update.isPending}
      error={conflict ? new Error(CONFLICT_MESSAGE) : update.error}
    >
      <DetailFields
        initial={system}
        codeEditable={allows(workspace, "source_system.change_code")}
        codeLocked={system.code_locked}
      />
    </EntityFormDialog>
  );
}
