"use client";

import { Check, ChevronsUpDown, FileSearch, History, LayoutGrid, Settings } from "lucide-react";
import Link from "next/link";
import { useState } from "react";

import { ROLE_LABELS, useWorkspace, useWorkspaces } from "../api/workspaces";
import { Badge } from "../components/ui/badge";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "../components/ui/popover";
import { cn } from "../lib/utils";
import { findFolder } from "./folders";
import { FolderTree } from "./FolderTree";
import { useWorkspaceFolders } from "./useWorkspaceFolders";
import { Loading } from "../shell/Loading";

/** The Workspace's id when `pathname` is a Workspace's page (not "new", not a sub-page). */
export function workspaceIdOf(pathname: string): string | null {
  const id = /^\/workspaces\/([^/]+)$/.exec(pathname)?.[1];
  return id && id !== "new" ? decodeURIComponent(id) : null;
}

/**
 * The labels from the Workspace down to its selected folder, for the top bar's location
 * trail (empty until the Workspace has loaded).
 */
export function useWorkspaceTrail(workspaceId: string) {
  const workspace = useWorkspace(workspaceId);
  const { root, folder, managementPage } = useWorkspaceFolders(
    workspaceId,
    workspace.data?.name ?? "",
  );
  if (!workspace.data) {
    return { labels: [] };
  }
  if (managementPage) {
    return { labels: [root.label, managementPage.label], separator: "/" };
  }
  const parts = folder.id === "" ? [] : folder.id.split("/");
  return {
    labels: [
      root.label,
      ...parts.map(
        (_, index) =>
          findFolder(root, parts.slice(0, index + 1).join("/"))?.label ?? "",
      ),
    ].filter(Boolean),
  };
}

function initials(name: string): string {
  return name
    .split(/\s+/)
    .filter(Boolean)
    .slice(0, 2)
    .map((word) => word[0]!.toUpperCase())
    .join("");
}

/** The Workspaces to switch to; fetched only once the switcher is open. */
function SwitcherList({ currentId, onSelect }: { currentId: string; onSelect: () => void }) {
  const workspaces = useWorkspaces();
  const items = workspaces.data?.pages.flatMap((page) => page.items) ?? [];
  return (
    <>
      <p className="px-2 pt-1.5 pb-1 text-xs font-medium text-muted-foreground">
        Switch Workspace
      </p>
      {workspaces.isPending && (
        <Loading className="px-2 py-1" />
      )}
      {workspaces.isError && (
        <p role="alert" className="px-2 py-1">
          Could not load the Workspaces.
        </p>
      )}
      <ul className="flex max-h-72 flex-col gap-0.5 overflow-y-auto">
        {items.map((workspace) => {
          const current = workspace.id === currentId;
          return (
            <li key={workspace.id}>
              <Link
                href={`/workspaces/${workspace.id}`}
                onClick={onSelect}
                aria-current={current ? "page" : undefined}
                className="flex items-center gap-2.5 rounded-md px-2 py-1.5 transition-colors duration-120 hover:bg-muted aria-[current=page]:bg-primary-subtle"
              >
                <span
                  aria-hidden
                  className={cn(
                    "grid size-7 shrink-0 place-items-center rounded-md text-2xs font-semibold",
                    current ? "bg-primary text-primary-foreground" : "bg-muted text-muted-foreground",
                  )}
                >
                  {initials(workspace.name)}
                </span>
                <span className="flex min-w-0 flex-1 flex-col">
                  <span className={cn("truncate", current && "font-medium")}>{workspace.name}</span>{" "}
                  <span className="text-xs text-muted-foreground">{ROLE_LABELS[workspace.role]}</span>
                </span>
                {workspace.status === "archived" && (
                  <>{" "}<Badge variant="neutral" dot>Archived</Badge></>
                )}
                {current && <Check aria-hidden className="size-4 shrink-0 text-primary" />}
              </Link>
            </li>
          );
        })}
      </ul>
      <div className="mt-1.5 border-t border-border pt-1.5">
        <Link
          href="/"
          onClick={onSelect}
          className="flex h-8 items-center gap-2 rounded-md px-2 text-muted-foreground transition-colors duration-120 hover:bg-muted hover:text-foreground"
        >
          <LayoutGrid aria-hidden className="size-4" />
          All Workspaces
        </Link>
      </div>
    </>
  );
}

/**
 * The sidebar inside a Workspace (prototype "Workspace" screen): the Workspace switcher
 * the folder tree and management links, which share the `folder` URL parameter.
 */
export function WorkspaceSidebar({ workspaceId }: { workspaceId: string }) {
  const workspace = useWorkspace(workspaceId);
  const name = workspace.data?.name ?? "";
  const role = workspace.data ? ROLE_LABELS[workspace.data.role] : "";
  const domain = workspace.data?.domain;
  const { root, folder, select, management } = useWorkspaceFolders(workspaceId, name);
  const [switcherOpen, setSwitcherOpen] = useState(false);

  return (
    <>
      <Popover open={switcherOpen} onOpenChange={setSwitcherOpen}>
        <PopoverTrigger asChild>
          <button
            type="button"
            aria-label={`Workspace: ${name || "loading"}. Switch Workspace`}
            className="flex w-full items-center gap-2.5 rounded-lg border border-border bg-surface-raised p-2 text-start font-medium text-foreground transition-colors duration-120 outline-primary hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 data-[state=open]:bg-muted"
          >
            <span
              aria-hidden
              className="grid size-8 shrink-0 place-items-center rounded-lg bg-primary text-xs font-semibold text-primary-foreground"
            >
              {initials(name)}
            </span>
            <span className="flex min-w-0 flex-1 flex-col">
              <span className="truncate">{name}</span>
              <span className="truncate text-xs font-normal text-muted-foreground">
                {role}{domain && ` · ${domain}`}
              </span>
            </span>
            <ChevronsUpDown
              aria-hidden
              className="size-4 shrink-0 text-subtle-foreground"
            />
          </button>
        </PopoverTrigger>
        <PopoverContent
          align="start"
          className="w-70 rounded-pill p-1.5"
          aria-label="Workspaces"
        >
          <SwitcherList currentId={workspaceId} onSelect={() => setSwitcherOpen(false)} />
        </PopoverContent>
      </Popover>
      {workspace.data && (
        <>
          <p className={labelClasses}>Workspace</p>
          <nav aria-label="Folders">
            <FolderTree root={root} selected={folder.id} onSelect={select} />
          </nav>
          <p className={labelClasses}>Workspace management</p>
          <nav aria-label="Workspace management">
            {management.map(({ id, label }) => {
              const Icon = managementIcons[id];
              return (
                <Link
                  key={id}
                  href={`/workspaces/${encodeURIComponent(workspaceId)}?folder=${id}`}
                  aria-current={folder.id === id ? "page" : undefined}
                  className="flex h-7 items-center gap-1.5 rounded-md px-2 text-muted-foreground transition-colors duration-120 outline-primary hover:bg-muted hover:text-foreground focus-visible:outline-2 focus-visible:-outline-offset-2 aria-[current=page]:bg-primary-subtle aria-[current=page]:font-medium aria-[current=page]:text-foreground aria-[current=page]:[&_svg]:text-primary"
                >
                  <Icon aria-hidden className="size-4 shrink-0 text-subtle-foreground" />
                  {label}
                </Link>
              );
            })}
          </nav>
        </>
      )}
    </>
  );
}

const labelClasses = "px-2 pt-4 pb-1 text-2xs font-medium tracking-wider text-subtle-foreground uppercase";

const managementIcons = {
  settings: Settings,
  "document-index": FileSearch,
  audit: History,
};
