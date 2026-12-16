"use client";

import { Archive, ArchiveRestore, Folder, MoreHorizontal, Pencil, Plus, Trash2 } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";

import {
  useNewWorkspaceModels,
  type ModelChoice,
  type NewWorkspaceModels,
} from "../api/workspaceAi";
import {
  ROLE_LABELS,
  allows,
  useArchiveWorkspace,
  useCreateWorkspace,
  useDeleteWorkspace,
  useUnarchiveWorkspace,
  useUpdateWorkspace,
  useWorkspaces,
  type Workspace,
} from "../api/workspaces";
import { EmptyState } from "../components/EmptyState";
import { EntityFormDialog } from "../components/entity/EntityFormDialog";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { FieldSelect } from "../components/ui/field-select";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu";
import { Input } from "../components/ui/input";
import { toast } from "../components/ui/sonner";
import { relativeTime } from "../lib/relativeTime";
import { cn } from "../lib/utils";
import { Loading } from "../shell/Loading";
import { DetailsFields, detailsFrom } from "./DetailsFields";
import { ErrorText, Hint, labelClasses } from "./parts";

/** The Workspaces the signed-in user is a member of, with their role in each. */
export function WorkspaceListPage() {
  const workspaces = useWorkspaces();
  const [creating, setCreating] = useState(false);
  const archivedOnLoad = useRef(new Map<string, boolean>());
  const items = workspaces.data?.pages.flatMap((page) => page.items) ?? [];
  for (const workspace of items) {
    // This cache intentionally captures each ID's first loaded status during render.
    // eslint-disable-next-line react-hooks/refs
    if (!archivedOnLoad.current.has(workspace.id)) {
      // eslint-disable-next-line react-hooks/refs
      archivedOnLoad.current.set(workspace.id, workspace.status === "archived");
    }
  }
  const orderedItems = [
    // eslint-disable-next-line react-hooks/refs
    ...items.filter((workspace) => !archivedOnLoad.current.get(workspace.id)),
    // eslint-disable-next-line react-hooks/refs
    ...items.filter((workspace) => archivedOnLoad.current.get(workspace.id)),
  ];
  const empty = !workspaces.isPending && !workspaces.error && items.length === 0;
  const createButton = (variant: "primary" | "secondary") => (
    <Button variant={variant} onClick={() => setCreating(true)}>
      {!empty && <Plus aria-hidden />}
      New workspace
    </Button>
  );

  return (
    <section className="flex w-full max-w-300 flex-col gap-5">
      <div className="flex justify-start">
        <h1 className="sr-only">Workspaces</h1>
        {createButton(empty ? "secondary" : "primary")}
      </div>
      {workspaces.isPending ? (
        <Loading />
      ) : workspaces.error ? (
        <ErrorText>Could not load your Workspaces: {workspaces.error.message}</ErrorText>
      ) : empty ? (
        <EmptyState
          className="min-h-116 justify-center p-8"
          icon={
            <span className="grid size-10 place-items-center rounded-pill bg-muted text-muted-foreground">
              <Folder />
            </span>
          }
          title={<h2 className="mt-2">No Workspaces yet</h2>}
          action={createButton("primary")}
        >
          <span className="block max-w-90">
            You are not a member of any Workspace yet. Create one to get started.
          </span>
        </EmptyState>
      ) : (
        <>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-[repeat(auto-fill,minmax(320px,1fr))]">
            {orderedItems.map((workspace) => (
              <WorkspaceCard key={workspace.id} workspace={workspace} />
            ))}
          </div>
          {workspaces.hasNextPage && (
            <Button
              variant="secondary"
              className="self-center"
              disabled={workspaces.isFetchingNextPage}
              onClick={() => void workspaces.fetchNextPage()}
            >
              Load more
            </Button>
          )}
        </>
      )}
      <CreateWorkspaceDialog open={creating} onOpenChange={setCreating} />
    </section>
  );
}

/** Create a Workspace; the creator becomes its owner and lands on it. */
function CreateWorkspaceDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const create = useCreateWorkspace();
  const router = useRouter();
  const models = useNewWorkspaceModels();
  const picked = (form: FormData, field: string) =>
    String(form.get(field) ?? "") || null;

  return (
    <EntityFormDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) create.reset();
        onOpenChange(next);
      }}
      title="New workspace"
      description="You become its owner and can add members once it exists."
      submitLabel="Create Workspace"
      onSubmit={(form) => {
        if (models.data === undefined) return;
        create.mutate(
          {
            ...detailsFrom(form),
            agent_model_id: picked(form, "agent"),
            light_model_id: picked(form, "light"),
            embedding_model_id: picked(form, "embedding"),
          },
          {
            onSuccess: (workspace) =>
              router.push(`/workspaces/${workspace.id}`),
          },
        );
      }}
      pending={models.data === undefined || create.isPending}
      error={create.error ?? models.error}
    >
      <DetailsFields />
      {models.data && <NewWorkspaceModelFields offered={models.data} />}
    </EntityFormDialog>
  );
}

/**
 * The new Workspace's models: an optional default agent model, an optional light model
 * when there is an agent, and its embedding model (optional only when no model
 * has the Embedding role). An internal-only Workspace is offered internal models only.
 */
function NewWorkspaceModelFields({ offered }: { offered: NewWorkspaceModels }) {
  const { agent, light, embedding } = offered.choices;
  const [pickedAgent, setPickedAgent] = useState<string>();
  const [lightId, setLightId] = useState("");
  const agentId = pickedAgent ?? agent[0]?.id ?? "";
  const option = (m: ModelChoice) => ({ value: m.id, label: `${m.name} (${m.provider_name})` });
  return (
    <>
      {offered.internal_only && (
        <Hint>
          This Workspace starts internal-only, so only internal models are
          offered.
        </Hint>
      )}
      <div className={labelClasses}>
        <label htmlFor="new-workspace-agent">Default agent model</label>
        <FieldSelect
          id="new-workspace-agent"
          name="agent"
          value={agentId}
          onValueChange={(id) => {
            setPickedAgent(id);
            if (!id) setLightId("");
          }}
          options={[{ value: "", label: "None: AI features are off" }, ...agent.map(option)]}
        />
      </div>
      {light.length > 0 && (
        <div className={labelClasses}>
          <label htmlFor="new-workspace-light">Light model</label>
          <FieldSelect
            id="new-workspace-light"
            name="light"
            value={lightId}
            onValueChange={setLightId}
            disabled={!agentId}
            options={[{ value: "", label: agentId ? "None: light tasks use the agent model" : "None" }, ...light.map(option)]}
          />
        </div>
      )}
      {embedding.length > 0 ? (
        <>
          <div className={labelClasses}>
            <label htmlFor="new-workspace-embedding">Embedding model</label>
            <FieldSelect
              id="new-workspace-embedding"
              name="embedding"
              required
              defaultValue={embedding[0]?.id}
              options={embedding.map(option)}
            />
          </div>
          <Hint>
            Used to search this workspace&apos;s documents. It can be changed
            until documents are indexed.
          </Hint>
        </>
      ) : (
        <Hint>
          No model has the Embedding role yet, so document search is unavailable
          until an owner sets an embedding model.
        </Hint>
      )}
      {light.length > 0 && (
        <Hint>Picking “None” for the agent model locks the light model to None. The embedding model stays.</Hint>
      )}
    </>
  );
}

/** A Workspace's details and the actions available to the signed-in member. */
function WorkspaceCard({ workspace }: { workspace: Workspace }) {
  const archive = useArchiveWorkspace(workspace.id);
  const unarchive = useUnarchiveWorkspace(workspace.id);
  const [dialog, setDialog] = useState<"edit" | "delete" | null>(null);
  const menuTrigger = useRef<HTMLButtonElement>(null);
  const openingDialog = useRef(false);

  const canEdit = allows(workspace, "workspace.edit");
  const canArchive = allows(workspace, "workspace.archive");
  const canUnarchive = allows(workspace, "workspace.unarchive");
  const canDelete = allows(workspace, "workspace.delete");
  const hasOtherActions = canEdit || canArchive || canUnarchive;
  const problem = archive.error ?? unarchive.error;
  const archived = workspace.status === "archived";
  const nameId = `workspace-name-${workspace.id}`;
  const initials = workspace.name
    .trim()
    .split(/\s+/, 2)
    .map(([initial]) => initial)
    .join("")
    .toUpperCase();

  function openDialog(next: "edit" | "delete") {
    // Let the dialog remember the menu trigger as its opener without the menu
    // taking focus back from the dialog when it closes.
    openingDialog.current = true;
    menuTrigger.current?.focus();
    setDialog(next);
  }

  return (
    <article
      aria-labelledby={nameId}
      className={cn(
        "relative flex min-h-44 min-w-0 cursor-pointer flex-col gap-3 rounded-pill border border-border p-5 transition-colors duration-120 hover:border-border-strong has-aria-expanded:border-border-strong motion-reduce:transition-none",
        archived ? "bg-surface" : "bg-surface-raised",
      )}
    >
      <div className="flex items-start gap-3">
        <span
          aria-hidden
          className="flex size-8 shrink-0 items-center justify-center rounded-md border border-border bg-muted font-mono text-xs font-medium text-muted-foreground"
        >
          {initials}
        </span>
        <div className="min-w-0 flex-1">
          <h3 id={nameId} className="text-md font-medium">
            <Link
              href={`/workspaces/${workspace.id}`}
              title={workspace.name}
              className={cn(
                "after:absolute after:inset-0 after:rounded-pill focus-visible:outline-none focus-visible:after:outline-2 focus-visible:after:outline-offset-2 focus-visible:after:outline-primary block cursor-pointer truncate no-underline hover:text-primary",
                archived ? "text-muted-foreground" : "text-foreground",
              )}
            >
              {workspace.name}
            </Link>
          </h3>
          <p className="wrap-break-word text-sm text-muted-foreground">{workspace.domain}</p>
        </div>
        {(hasOtherActions || canDelete) && (
          <DropdownMenu modal={false}>
            <DropdownMenuTrigger asChild>
              <Button
                ref={menuTrigger}
                type="button"
                variant="ghost"
                size="icon"
                className="-me-1 relative z-10 size-7 aria-expanded:bg-muted"
                aria-label={`Actions for ${workspace.name}`}
              >
                <MoreHorizontal aria-hidden />
              </Button>
            </DropdownMenuTrigger>
            <DropdownMenuContent
              align="end"
              className="min-w-42 rounded-pill"
              sideOffset={0}
              onCloseAutoFocus={(event) => {
                if (openingDialog.current) {
                  event.preventDefault();
                  openingDialog.current = false;
                }
              }}
            >
              {canEdit && (
                <DropdownMenuItem onSelect={() => openDialog("edit")}>
                  <Pencil aria-hidden className="text-foreground!" />
                  Edit
                </DropdownMenuItem>
              )}
              {canArchive && (
                <DropdownMenuItem disabled={archive.isPending} onSelect={() => archive.mutate()}>
                  <Archive aria-hidden className="text-foreground!" />
                  Archive
                </DropdownMenuItem>
              )}
              {canUnarchive && (
                <DropdownMenuItem disabled={unarchive.isPending} onSelect={() => unarchive.mutate()}>
                  <ArchiveRestore aria-hidden className="text-foreground!" />
                  Unarchive
                </DropdownMenuItem>
              )}
              {canDelete && hasOtherActions && <DropdownMenuSeparator />}
              {canDelete && (
                <DropdownMenuItem variant="danger" onSelect={() => openDialog("delete")}>
                  <Trash2 aria-hidden />
                  Delete
                </DropdownMenuItem>
              )}
            </DropdownMenuContent>
          </DropdownMenu>
        )}
      </div>
      <div className="flex-1">
        <p
          className={cn(
            "line-clamp-2 wrap-break-word text-sm",
            workspace.description ? "text-muted-foreground" : "text-subtle-foreground",
          )}
        >
          {workspace.description || "No description"}
        </p>
      </div>
      <div className="flex flex-wrap items-center gap-1.5">
        <Badge variant="accent" className="px-2">{ROLE_LABELS[workspace.role]}</Badge>
        {archived && <Badge variant="neutral" className="border border-border px-2">Archived</Badge>}
        <time
          className="ms-auto text-xs text-subtle-foreground"
          dateTime={workspace.updated_at}
          title={new Date(workspace.updated_at).toLocaleString()}
        >
          Updated {relativeTime(workspace.updated_at)}
        </time>
      </div>
      {problem && <ErrorText>{problem.message}</ErrorText>}
      <EditWorkspaceDialog
        workspace={workspace}
        open={dialog === "edit"}
        onOpenChange={(open) => setDialog(open ? "edit" : null)}
      />
      <DeleteWorkspaceDialog
        workspace={workspace}
        open={dialog === "delete"}
        onOpenChange={(open) => setDialog(open ? "delete" : null)}
      />
    </article>
  );
}

function EditWorkspaceDialog({
  workspace,
  open,
  onOpenChange,
}: {
  workspace: Workspace;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const update = useUpdateWorkspace(workspace.id);

  return (
    <EntityFormDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) update.reset();
        onOpenChange(next);
      }}
      title="Edit workspace"
      description={workspace.name}
      submitLabel="Save"
      onSubmit={(form) =>
        update.mutate(
          { version: workspace.version, ...detailsFrom(form) },
          {
            onSuccess: () => {
              toast.success("Saved.");
              onOpenChange(false);
            },
          },
        )
      }
      pending={update.isPending}
      error={update.error}
    >
      <DetailsFields initial={workspace} />
    </EntityFormDialog>
  );
}

/** Deleting is permanent, so the Workspace's name is typed to confirm. */
function DeleteWorkspaceDialog({
  workspace,
  open,
  onOpenChange,
}: {
  workspace: Workspace;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const remove = useDeleteWorkspace(workspace.id);
  const [typed, setTyped] = useState("");

  return (
    <EntityFormDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) {
          remove.reset();
          setTyped("");
        }
        onOpenChange(next);
      }}
      title={`Delete ${workspace.name}?`}
      description={
        <>
          Deleting is permanent and removes everything in the Workspace. Type
          its name, <strong>{workspace.name}</strong>, to confirm.
        </>
      }
      submitLabel="Delete Workspace"
      onSubmit={() => remove.mutate(workspace.name)}
      pending={remove.isPending || typed !== workspace.name}
      error={remove.error}
    >
      <label className={labelClasses}>
        Workspace name
        <Input
          value={typed}
          autoComplete="off"
          onChange={(event) => setTyped(event.target.value)}
        />
      </label>
    </EntityFormDialog>
  );
}
