"use client";

import { Archive, Trash2, UserCheck } from "lucide-react";
import { useState } from "react";

import {
  useAdminWorkspaces,
  useReassignOwner,
  type AdminWorkspace,
} from "../api/adminWorkspaces";
import { useUsers } from "../api/users";
import { useArchiveWorkspace, useDeleteWorkspace } from "../api/workspaces";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { EntityFormDialog } from "../components/entity/EntityFormDialog";
import {
  EntityRowMenu,
  EntityTable,
  type EntityColumn,
} from "../components/entity/EntityTable";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Popover, PopoverContent, PopoverTrigger } from "../components/ui/popover";
import { toast } from "../components/ui/sonner";
import { PageHeader } from "../components/PageHeader";
import { relativeTime } from "../lib/relativeTime";
import { cn } from "../lib/utils";
import { NativeSelect, labelClasses } from "./parts";

const WORKSPACE_COLUMNS: EntityColumn<AdminWorkspace>[] = [
  {
    header: "Name",
    className: "font-medium",
    cell: (workspace) => (
      <div className={cn("flex items-center gap-2.5", workspace.status === "archived" && "text-muted-foreground")}>
        <span aria-hidden className="grid size-7 shrink-0 place-items-center rounded-md border border-border bg-muted font-mono text-2xs text-muted-foreground">
          {workspace.name.trim().split(/\s+/, 2).map(([initial]) => initial).join("").toUpperCase()}
        </span>
        <span className="max-w-52 truncate" title={workspace.name}>{workspace.name}</span>
      </div>
    ),
  },
  {
    header: "Status",
    cell: (workspace) => (
      <Badge
        variant={workspace.status === "archived" ? "neutral" : "success"}
        dot
      >
        {workspace.status === "archived" ? "Archived" : "Active"}
      </Badge>
    ),
  },
  {
    header: "Owners",
    cell: (workspace) => <WorkspaceOwners workspace={workspace} />,
  },
  {
    header: "Members",
    className: "text-right tabular-nums",
    cell: (workspace) => workspace.member_count.toLocaleString(),
  },
  {
    header: "Created",
    className: "text-muted-foreground",
    cell: (workspace) => (
      <time dateTime={workspace.created_at}>
        {new Date(workspace.created_at).toLocaleDateString("en-GB", {
          day: "numeric", month: "short", year: "numeric",
        })}
      </time>
    ),
  },
  {
    header: "Updated",
    className: "text-muted-foreground",
    cell: (workspace) => (
      <time dateTime={workspace.updated_at} title={new Date(workspace.updated_at).toLocaleString()}>
        {relativeTime(workspace.updated_at)}
      </time>
    ),
  },
];

/**
 * Every Workspace's metadata (story 21): name, owners, member count and dates, never
 * its content. A Workspace whose owners are all deactivated can be given a new owner
 * (story 22); an active one can be archived, and an archived one deleted.
 */
export function WorkspacesPage() {
  const workspaces = useAdminWorkspaces();

  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        title="Workspaces"
        description="Every Workspace's name, owners and size. Never its content."
      />
      <EntityTable
        rows={workspaces.data?.pages.flatMap((page) => page.items)}
        rowKey={(workspace) => workspace.id}
        rowLabel={(workspace) => workspace.name}
        columns={WORKSPACE_COLUMNS}
        actions={(workspace) => <WorkspaceActions workspace={workspace} />}
        isPending={workspaces.isPending}
        error={workspaces.error}
        loadErrorPrefix="Could not load the Workspaces:"
        emptyMessage="There are no Workspaces."
        count="Workspaces"
        hasMore={workspaces.hasNextPage}
        isLoadingMore={workspaces.isFetchingNextPage}
        onLoadMore={() => void workspaces.fetchNextPage()}
      />
    </section>
  );
}

function WorkspaceOwners({ workspace }: { workspace: AdminWorkspace }) {
  const [first, ...rest] = workspace.owners;
  return (
    <div className={workspace.status === "archived" ? "text-muted-foreground" : undefined}>
      <div className="flex items-center gap-2">
        {first && (
          <span className={cn("max-w-48 truncate", !first.is_active && "text-subtle-foreground")} title={first.display_name}>
            {first.display_name}
          </span>
        )}
        {rest.length > 0 && (
          <Popover>
            <PopoverTrigger asChild>
              <Button type="button" variant="ghost" className="h-5 px-1 text-sm font-normal text-subtle-foreground">
                +{rest.length} more
              </Button>
            </PopoverTrigger>
            <PopoverContent align="start" className="max-h-64 overflow-y-auto rounded-pill p-3" aria-label="More owners">
              <ul className="flex flex-col gap-2">
                {rest.map((owner) => (
                  <li key={owner.user_id}>
                    <p className={owner.is_active ? undefined : "text-subtle-foreground"}>{owner.display_name}</p>
                    <OwnerEmail owner={owner} />
                  </li>
                ))}
              </ul>
            </PopoverContent>
          </Popover>
        )}
        {!workspace.has_active_owner && <Badge variant="warning" dot>No active owner</Badge>}
      </div>
      {first && <OwnerEmail owner={first} />}
    </div>
  );
}

function OwnerEmail({ owner }: { owner: AdminWorkspace["owners"][number] }) {
  return (
    <p className="max-w-64 truncate text-xs text-subtle-foreground" title={owner.email}>
      {owner.email}{!owner.is_active && " · deactivated"}
    </p>
  );
}

/** What an admin can do to one Workspace: reassign when orphaned, archive, delete once archived. */
function WorkspaceActions({ workspace }: { workspace: AdminWorkspace }) {
  const [reassigning, setReassigning] = useState(false);
  const [archiving, setArchiving] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const archived = workspace.status === "archived";

  return (
    <>
      <div className="flex justify-end">
        <EntityRowMenu
          name={workspace.name}
          items={[
            !workspace.has_active_owner && {
              label: "Reassign ownership",
              icon: UserCheck,
              opensDialog: true,
              onSelect: () => setReassigning(true),
            },
            archived ? {
              label: "Delete",
              icon: Trash2,
              danger: true,
              opensDialog: true,
              onSelect: () => setDeleting(true),
            } : {
              label: "Archive",
              icon: Archive,
              opensDialog: true,
              onSelect: () => setArchiving(true),
            },
          ]}
        />
      </div>
      {!workspace.has_active_owner && (
        <ReassignDialog
          workspace={workspace}
          open={reassigning}
          onOpenChange={setReassigning}
        />
      )}
      {!archived && (
        <ArchiveDialog
          workspace={workspace}
          open={archiving}
          onOpenChange={setArchiving}
        />
      )}
      {archived && (
        <DeleteDialog
          workspace={workspace}
          open={deleting}
          onOpenChange={setDeleting}
        />
      )}
    </>
  );
}

function ArchiveDialog({
  workspace,
  open,
  onOpenChange,
}: {
  workspace: AdminWorkspace;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const archive = useArchiveWorkspace(workspace.id);
  return (
    <ConfirmDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) archive.reset();
        onOpenChange(next);
      }}
      title={`Archive ${workspace.name}?`}
      description="Archiving makes the Workspace read-only. Its owners can unarchive it later."
      confirmLabel="Archive"
      pending={archive.isPending}
      error={archive.error}
      onConfirm={() =>
        archive.mutate(undefined, {
          onSuccess: () => {
            toast.success(`${workspace.name} archived.`);
            onOpenChange(false);
          },
        })
      }
    />
  );
}

/** Deleting is permanent: the Workspace's name must be typed to confirm. */
function DeleteDialog({
  workspace,
  open,
  onOpenChange,
}: {
  workspace: AdminWorkspace;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const remove = useDeleteWorkspace(workspace.id);
  const [typed, setTyped] = useState("");
  return (
    <ConfirmDialog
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
      confirmLabel="Delete Workspace"
      confirmDisabled={typed !== workspace.name}
      pending={remove.isPending}
      error={remove.error}
      onConfirm={() =>
        remove.mutate(typed, {
          onSuccess: () => {
            toast.success(`${workspace.name} deleted.`);
            onOpenChange(false);
          },
        })
      }
    >
      <label className={labelClasses}>
        Workspace name
        <Input
          value={typed}
          onChange={(event) => setTyped(event.target.value)}
        />
      </label>
    </ConfirmDialog>
  );
}

/** Picks an active user to become the owner of a Workspace nobody active owns. */
function ReassignDialog({
  workspace,
  open,
  onOpenChange,
}: {
  workspace: AdminWorkspace;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const reassign = useReassignOwner();
  const users = useUsers({ active: true });
  const candidates = users.data?.pages.flatMap((page) => page.items) ?? [];

  function onSubmit(form: FormData) {
    const userId = String(form.get("user") ?? "");
    if (userId) {
      reassign.mutate(
        { workspaceId: workspace.id, userId },
        {
          onSuccess: () => {
            onOpenChange(false);
            toast.success(`New owner set for ${workspace.name}.`);
          },
        },
      );
    }
  }

  return (
    <EntityFormDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) reassign.reset();
        onOpenChange(next);
      }}
      title={`Reassign ${workspace.name}`}
      description="Every owner is deactivated: choose an active user to become the owner."
      submitLabel="Make owner"
      onSubmit={onSubmit}
      pending={reassign.isPending}
      error={reassign.error}
    >
      <label className={labelClasses}>
        New owner
        <NativeSelect name="user" defaultValue="">
          <option value="" disabled>
            Choose a user
          </option>
          {candidates.map((user) => (
            <option key={user.id} value={user.id}>
              {user.display_name} ({user.email})
            </option>
          ))}
        </NativeSelect>
      </label>
    </EntityFormDialog>
  );
}
