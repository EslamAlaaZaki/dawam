"use client";

import Link from "next/link";
import { KeyRound, MailPlus, Pencil, Shield, ShieldOff, UserCheck, UserPlus, UserX } from "lucide-react";
import { useState } from "react";

import { useMe } from "../api/queries";
import {
  useCreateUser,
  useForcePasswordReset,
  useUpdateUser,
  useUsers,
  type AdminUser,
  type UserFilters,
} from "../api/users";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { EntityFormDialog } from "../components/entity/EntityFormDialog";
import { EntityRowMenu, EntityTable, type EntityColumn } from "../components/entity/EntityTable";
import { FilterBar } from "../components/FilterBar";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { toast } from "../components/ui/sonner";
import { PageHeader } from "../components/PageHeader";
import { relativeTime } from "../lib/relativeTime";
import { cn } from "../lib/utils";
import { FieldSelect } from "../components/ui/field-select";
import { ErrorText, labelClasses } from "./parts";

const ROLES = { admin: "Admin", user: "User" } as const;
const ROLE_CHOICES = Object.entries(ROLES).map(([value, label]) => ({ value, label }));
const STATUS_CHOICES = [
  { value: "active", label: "Active" },
  { value: "deactivated", label: "Deactivated" },
];

const USER_COLUMNS: EntityColumn<AdminUser>[] = [
  {
    header: "Email",
    cell: (user) => (
      <span className={user.is_active ? "text-muted-foreground" : "text-subtle-foreground"}>
        {user.email}
      </span>
    ),
  },
  {
    header: "Role",
    cell: (user) =>
      user.system_role === "admin" ? (
        <Badge variant="accent">{ROLES.admin}</Badge>
      ) : (
        <span className="text-muted-foreground">{ROLES.user}</span>
      ),
  },
  {
    header: "Status",
    cell: (user) => (
      <Badge
        variant={
          !user.is_active
            ? "danger"
            : user.must_change_password
              ? "warning"
              : "success"
        }
        dot
      >
        {!user.is_active ? "Deactivated" : user.must_change_password ? "Temporary password" : "Active"}
      </Badge>
    ),
  },
  {
    header: "Last sign-in",
    className: "text-muted-foreground",
    cell: (user) => user.last_login_at ? (
      <time
        dateTime={user.last_login_at}
        title={new Date(user.last_login_at).toLocaleString()}
        className={user.is_active ? undefined : "text-subtle-foreground"}
      >
        {relativeTime(user.last_login_at)}
      </time>
    ) : "Never",
  },
];

/** Every user, searched and filtered, with what an admin can do to each (stories 14-19). */
export function UsersPage() {
  const [search, setSearch] = useState("");
  const [role, setRole] = useState("");
  const [status, setStatus] = useState("");
  const filters: UserFilters = {
    ...(search.trim() && { q: search.trim() }),
    ...((role === "admin" || role === "user") && { role }),
    ...(status && { active: status === "active" }),
  };
  const me = useMe();
  const users = useUsers(filters);
  const [creating, setCreating] = useState(false);
  const createButton = (
    <Button variant="secondary" onClick={() => setCreating(true)}>
      <UserPlus aria-hidden />
      Create user
    </Button>
  );

  return (
    <section className="flex flex-col gap-4">
      <PageHeader
        title="Users"
        description="Everyone who can sign in to this DAWAM server."
        actions={
          <>
            {createButton}
            <Button asChild variant="primary">
              <Link href="/admin/invitations">
                <MailPlus aria-hidden />
                Invite user
              </Link>
            </Button>
          </>
        }
      />
      <FilterBar
        label="Filter users"
        search={{ placeholder: "Search name or email", value: search, onChange: setSearch }}
        filters={[
          { name: "Role", anyLabel: "Any role", choices: ROLE_CHOICES, value: role, onChange: setRole },
          { name: "Status", anyLabel: "Any status", choices: STATUS_CHOICES, value: status, onChange: setStatus },
        ]}
        onClear={() => {
          setSearch("");
          setRole("");
          setStatus("");
        }}
      />
      <EntityTable
        rows={users.data?.pages.flatMap((page) => page.items)}
        rowKey={(user) => user.id}
        rowLabel={(user) => user.email}
        columns={[
          { header: "Name", cell: (user) => <UserName user={user} isMe={me.data?.id === user.id} /> },
          ...USER_COLUMNS,
        ]}
        actions={(user) => <UserActions user={user} isMe={me.data?.id === user.id} />}
        isPending={users.isPending}
        error={users.error}
        loadErrorPrefix="Could not load the users:"
        emptyMessage="No users match."
        emptyAction={createButton}
        count="users"
        hasMore={users.hasNextPage}
        isLoadingMore={users.isFetchingNextPage}
        onLoadMore={() => void users.fetchNextPage()}
      />
      <CreateUserDialog open={creating} onOpenChange={setCreating} />
    </section>
  );
}

function UserName({ user, isMe }: { user: AdminUser; isMe: boolean }) {
  const initials = user.display_name.trim().split(/\s+/, 2).map(([initial]) => initial).join("").toUpperCase();
  return (
    <div className={cn("flex items-center gap-2.5 font-medium", !user.is_active && "text-muted-foreground")}>
      <span aria-hidden className="grid size-7 shrink-0 place-items-center rounded-full border border-border bg-muted text-2xs text-muted-foreground">
        {initials}
      </span>
      <span className="max-w-52 truncate" title={user.display_name}>{user.display_name}</span>
      {isMe && <span className="text-xs font-normal text-subtle-foreground">You</span>}
    </div>
  );
}

/** What an admin can do to one user; users are never deleted. */
function UserActions({ user, isMe }: { user: AdminUser; isMe: boolean }) {
  const update = useUpdateUser();
  const reset = useForcePasswordReset();
  const [editing, setEditing] = useState(false);
  const [deactivating, setDeactivating] = useState(false);
  const admin = user.system_role === "admin";
  const problem = update.isError
    ? update.error
    : reset.isError
      ? reset.error
      : null;

  function forceReset() {
    reset.mutate(user.id, {
      onSuccess: (result) => {
        if (result.delivery === "sent") {
          toast.success(`Sessions ended; a reset link was emailed to ${user.email}.`);
        }
      },
    });
  }

  return (
    <>
      <div className="flex justify-end">
        <EntityRowMenu
          name={user.display_name}
          items={[
            { label: "Edit", icon: Pencil, opensDialog: true, onSelect: () => setEditing(true) },
            {
              label: admin ? "Make user" : "Make admin",
              icon: admin ? ShieldOff : Shield,
              disabled: update.isPending,
              onSelect: () => update.mutate({ id: user.id, system_role: admin ? "user" : "admin" }),
            },
            !isMe && user.is_active && {
              label: "Force password reset",
              icon: KeyRound,
              disabled: reset.isPending,
              onSelect: forceReset,
            },
            user.is_active ? {
              label: "Deactivate",
              icon: UserX,
              disabled: update.isPending,
              danger: true,
              opensDialog: true,
              onSelect: () => setDeactivating(true),
            } : {
              label: "Reactivate",
              icon: UserCheck,
              disabled: update.isPending,
              onSelect: () => update.mutate({ id: user.id, is_active: true }),
            },
          ]}
        />
      </div>
      {problem && !deactivating && <ErrorText>{problem.message}</ErrorText>}
      {reset.data?.delivery === "link_for_admin" && (
        <p className="mt-1.5 text-sm text-muted-foreground">
          Sessions ended. The reset link could not be emailed: share it from{" "}
          <Link
            href="/admin/email/links"
            className="font-medium text-foreground underline"
          >
            Links to share
          </Link>
          .
        </p>
      )}
      <EditUserDialog user={user} open={editing} onOpenChange={setEditing} />
      <ConfirmDialog
        open={deactivating}
        onOpenChange={(next) => {
          if (!next) update.reset();
          setDeactivating(next);
        }}
        title={`Deactivate ${user.email}?`}
        description="They are signed out at once and cannot sign in until you reactivate them."
        confirmLabel="Deactivate"
        pending={update.isPending}
        error={update.error}
        onConfirm={() =>
          update.mutate(
            { id: user.id, is_active: false },
            { onSuccess: () => setDeactivating(false) },
          )
        }
      />
    </>
  );
}

/** Edit one user; the API changes the role only, so the identity fields are read-only. */
function EditUserDialog({
  user,
  open,
  onOpenChange,
}: {
  user: AdminUser;
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const update = useUpdateUser();

  function onSubmit(form: FormData) {
    const system_role = form.get("system_role") === "admin" ? "admin" : "user";
    if (system_role === user.system_role) {
      onOpenChange(false);
      return;
    }
    update.mutate(
      { id: user.id, system_role },
      {
        onSuccess: () => {
          toast.success(`${user.email} updated.`);
          onOpenChange(false);
        },
      },
    );
  }

  return (
    <EntityFormDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) update.reset();
        onOpenChange(next);
      }}
      title="Edit user"
      description={user.email}
      submitLabel="Save"
      onSubmit={onSubmit}
      pending={update.isPending}
      error={update.error}
    >
      <label className={labelClasses}>
        Email
        <Input value={user.email} readOnly />
      </label>
      <label className={labelClasses}>
        Display name
        <Input value={user.display_name} readOnly />
      </label>
      <SystemRoleField id="edit-user-role" defaultValue={user.system_role} />
    </EntityFormDialog>
  );
}

/**
 * Create a user with a temporary password (story 15a): they must change it at first
 * sign-in, so the admin never knows their real password.
 */
function CreateUserDialog({
  open,
  onOpenChange,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
}) {
  const create = useCreateUser();

  function onSubmit(form: FormData) {
    const email = String(form.get("email") ?? "");
    create.mutate(
      {
        email,
        display_name: String(form.get("display_name") ?? ""),
        system_role: form.get("system_role") === "admin" ? "admin" : "user",
        temporary_password: String(form.get("temporary_password") ?? ""),
      },
      {
        onSuccess: () => {
          toast.success(`${email} created.`);
          onOpenChange(false);
        },
      },
    );
  }

  return (
    <EntityFormDialog
      open={open}
      onOpenChange={(next) => {
        if (!next) create.reset();
        onOpenChange(next);
      }}
      title="Create user"
      description="Set up an account with a temporary password the user replaces at first sign-in."
      submitLabel="Create user"
      onSubmit={onSubmit}
      pending={create.isPending}
      error={create.error}
    >
      <label className={labelClasses}>
        Email
        <Input name="email" type="email" autoComplete="off" required />
      </label>
      <label className={labelClasses}>
        Display name
        <Input name="display_name" autoComplete="off" maxLength={200} required />
      </label>
      <SystemRoleField id="new-user-role" defaultValue="user" />
      <label className={labelClasses}>
        Temporary password
        <Input name="temporary_password" type="text" autoComplete="off" required />
      </label>
      <p className="text-sm text-muted-foreground">
        At least 10 characters, and not a common password. Give it to the user through a
        channel you trust; they must replace it when they first sign in.
      </p>
    </EntityFormDialog>
  );
}

function SystemRoleField({ id, defaultValue }: { id: string; defaultValue: string }) {
  return (
    <div className={labelClasses}>
      <label htmlFor={id}>System role</label>
      <FieldSelect
        id={id}
        name="system_role"
        defaultValue={defaultValue}
        options={[
          { value: "user", label: "User" },
          { value: "admin", label: "Admin" },
        ]}
      />
    </div>
  );
}
