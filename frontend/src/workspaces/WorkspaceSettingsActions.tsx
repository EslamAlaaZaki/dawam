"use client";

import { Archive, ArchiveRestore, LogOut, Trash2, type LucideIcon } from "lucide-react";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { useLeaveWorkspace } from "../api/members";
import {
  allows,
  useArchiveWorkspace,
  useDeleteWorkspace,
  useUnarchiveWorkspace,
  type Workspace,
} from "../api/workspaces";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { Tooltip, TooltipContent, TooltipTrigger } from "../components/ui/tooltip";
import { ErrorText, labelClasses } from "./parts";

/** Leaving and deleting ask first; archiving and unarchiving apply immediately. */
export function WorkspaceSettingsActions({ workspace }: { workspace: Workspace }) {
  const archive = useArchiveWorkspace(workspace.id);
  const unarchive = useUnarchiveWorkspace(workspace.id);
  const error = archive.error ?? unarchive.error;

  return (
    <div className="flex flex-col gap-3">
      <div className="flex items-start gap-3">
        <div className="min-w-0 flex-1">
          <h2 id="workspace-settings-title" className="text-base font-semibold">Settings</h2>
          <p className="mt-0.5 text-muted-foreground">
            This Workspace&apos;s details, its members, the AI models it uses, what they
            may see, and how its documents are searched.
          </p>
        </div>
        {allows(workspace, "workspace.leave") && <LeaveWorkspace workspaceId={workspace.id} />}
        {allows(workspace, "workspace.archive") && (
          <ActionButton label="Archive Workspace" icon={Archive} disabled={archive.isPending} onClick={() => archive.mutate()} />
        )}
        {allows(workspace, "workspace.unarchive") && (
          <ActionButton label="Unarchive Workspace" icon={ArchiveRestore} disabled={unarchive.isPending} onClick={() => unarchive.mutate()} />
        )}
        {allows(workspace, "workspace.delete") && <DeleteWorkspace workspace={workspace} />}
      </div>
      {error && <ErrorText>{error.message}</ErrorText>}
    </div>
  );
}

function ActionButton({
  label,
  icon: Icon,
  disabled,
  danger,
  onClick,
}: {
  label: string;
  icon: LucideIcon;
  disabled?: boolean;
  danger?: boolean;
  onClick: () => void;
}) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button
          type="button"
          size="icon"
          aria-label={label}
          className={danger ? "text-danger-strong" : "text-muted-foreground"}
          disabled={disabled}
          onClick={onClick}
        >
          <Icon aria-hidden />
        </Button>
      </TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

function LeaveWorkspace({ workspaceId }: { workspaceId: string }) {
  const leave = useLeaveWorkspace(workspaceId);
  const router = useRouter();
  const [asking, setAsking] = useState(false);

  return (
    <>
      <ActionButton label="Leave Workspace" icon={LogOut} disabled={leave.isPending} onClick={() => setAsking(true)} />
      <ConfirmDialog
        open={asking}
        onOpenChange={(next) => {
          if (!next) leave.reset();
          setAsking(next);
        }}
        title="Leave this Workspace?"
        description="You lose access to it until an owner adds you again."
        confirmLabel="Leave Workspace"
        pending={leave.isPending}
        error={leave.error}
        onConfirm={() =>
          leave.mutate(undefined, { onSuccess: () => router.push("/") })
        }
      />
    </>
  );
}

function DeleteWorkspace({ workspace }: { workspace: Workspace }) {
  const remove = useDeleteWorkspace(workspace.id);
  const router = useRouter();
  const [asking, setAsking] = useState(false);
  const [typed, setTyped] = useState("");

  function confirmDelete() {
    if (typed === workspace.name && !remove.isPending) {
      remove.mutate(typed, { onSuccess: () => router.push("/") });
    }
  }

  return (
    <>
      <ActionButton label="Delete Workspace" icon={Trash2} danger onClick={() => setAsking(true)} />
      <ConfirmDialog
        open={asking}
        onOpenChange={(next) => {
          if (!next) {
            remove.reset();
            setTyped("");
          }
          setAsking(next);
        }}
        title={`Delete ${workspace.name}?`}
        description={
          <>
            Deleting is permanent and removes everything in the Workspace. Type its
            name, <strong className="font-semibold text-foreground">{workspace.name}</strong>, to confirm.
          </>
        }
        confirmLabel="Delete Workspace"
        destructive
        pending={remove.isPending}
        error={remove.error}
        confirmDisabled={typed !== workspace.name}
        onConfirm={confirmDelete}
      >
        <label className={labelClasses}>
          Workspace name
          <Input
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter" && !event.nativeEvent.isComposing) {
                event.preventDefault();
                confirmDelete();
              }
            }}
          />
        </label>
      </ConfirmDialog>
    </>
  );
}
