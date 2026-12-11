"use client";

import {
  ArrowUpCircle,
  ChevronDown,
  Info,
  KeyRound,
  LogOut,
  RefreshCw,
  User,
} from "lucide-react";
import Link from "next/link";
import { useTheme } from "next-themes";
import type { ReactNode } from "react";
import type { LucideIcon } from "lucide-react";

import type { UpdateInfo } from "../api/queries";
import {
  useApiVersion,
  useCheckUpdates,
  useMe,
  useSignOut,
  useUpdates,
} from "../api/queries";
import { Badge } from "../components/ui/badge";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu";

const RELEASES_URL = "https://github.com/EslamAlaaZaki/dawam/releases";

const THEMES = [
  ["system", "System"],
  ["light", "Light"],
  ["dark", "Dark"],
] as const;

function initials(name: string): string {
  return (
    name
      .split(/\s+/)
      .filter(Boolean)
      .slice(0, 2)
      .map((word) => word[0]!.toUpperCase())
      .join("") || "?"
  );
}

/**
 * The menu's one update row: the status on the left (a link to the Releases list when a newer
 * DAWAM is out) and the refresh button on the right, which keeps the menu open.
 */
function UpdateRow({
  update,
  checking,
  checkedNow,
  version,
  onRefresh,
}: {
  update: UpdateInfo | undefined;
  checking: boolean;
  checkedNow: boolean;
  version: string | undefined;
  onRefresh: () => void;
}) {
  let text: ReactNode;
  if (checking) {
    text = (
      <Status
        icon={Info}
        label="Checking for updates…"
        caption="Asking GitHub"
        muted
      />
    );
  } else if (update?.status === "ok" && (update.newer_count ?? 0) > 0) {
    const count = update.newer_count!;
    text = (
      <DropdownMenuItem asChild className="min-w-0 flex-1 items-start">
        <a href={RELEASES_URL} target="_blank" rel="noopener">
          <ArrowUpCircle aria-hidden className="mt-0.5 text-primary!" />
          <span className="flex min-w-0 flex-1 flex-col gap-0.5">
            <span className="font-medium text-primary">
              DAWAM {update.latest} is available ↗
            </span>
            <span className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground">
              {count} newer {count === 1 ? "version" : "versions"}
              {update.includes_major && (
                <Badge variant="warning">Includes a major update</Badge>
              )}
            </span>
          </span>
        </a>
      </DropdownMenuItem>
    );
  } else if (update?.status === "ok") {
    text = (
      <Status
        icon={Info}
        label={`DAWAM ${update.current} is up to date`}
        caption={
          checkedNow ? "Checked just now" : "Checked when you opened DAWAM"
        }
      />
    );
  } else {
    text = (
      <Status
        icon={Info}
        label={version ? `DAWAM ${version}` : "DAWAM"}
        caption={
          checkedNow
            ? "Couldn't reach GitHub. Try again later."
            : "Not checked for updates"
        }
      />
    );
  }
  return (
    <div className="flex items-start gap-0.5">
      {text}
      <DropdownMenuItem
        aria-label="Check for updates"
        title="Check for updates"
        disabled={checking}
        onSelect={(event) => {
          event.preventDefault();
          onRefresh();
        }}
        className="size-8 shrink-0 justify-center p-0"
      >
        <RefreshCw aria-hidden />
      </DropdownMenuItem>
    </div>
  );
}

function Status({
  icon: Icon,
  label,
  caption,
  muted = false,
}: {
  icon: LucideIcon;
  label: string;
  caption: string;
  muted?: boolean;
}) {
  return (
    <div
      className={`flex min-w-0 flex-1 items-start gap-2 px-2 py-1.5 ${muted ? "text-subtle-foreground" : ""}`}
    >
      <Icon
        aria-hidden
        className="mt-0.5 size-4 shrink-0 text-subtle-foreground"
      />
      <span className="flex min-w-0 flex-1 flex-col gap-0.5">
        <span>{label}</span>
        <span className="text-xs text-subtle-foreground">{caption}</span>
      </span>
    </div>
  );
}

/** The top bar's user menu: profile, change password, the theme, the update check, and sign out. */
export function UserMenu() {
  const me = useMe();
  const signOut = useSignOut();
  const updates = useUpdates(Boolean(me.data));
  const checkUpdates = useCheckUpdates();
  const apiVersion = useApiVersion();
  const { theme = "system", setTheme } = useTheme();
  if (!me.data) {
    return null;
  }
  const update = updates.data;
  const updateAvailable =
    update?.status === "ok" && (update.newer_count ?? 0) > 0;
  return (
    <>
      {signOut.isError && (
        <span role="alert" className="text-sm text-danger-strong">
          Could not sign out: {signOut.error.message}
        </span>
      )}
      <DropdownMenu>
        <DropdownMenuTrigger
          aria-label={
            updateAvailable ? "User menu, update available" : undefined
          }
          className="ms-1 flex h-8 items-center gap-2 rounded-md ps-1 pe-1.5 text-foreground transition-colors duration-120 outline-primary hover:bg-muted focus-visible:outline-2 focus-visible:outline-offset-2 data-[state=open]:bg-muted"
        >
          <span
            aria-hidden
            className="relative grid size-6 place-items-center rounded-full bg-primary-subtle text-2xs font-semibold text-primary"
          >
            {initials(me.data.display_name)}
            {updateAvailable && (
              <i
                aria-hidden
                className="absolute -end-0.5 -top-0.5 size-2 rounded-full bg-primary ring-2 ring-background"
              />
            )}
          </span>
          <span className="hidden max-w-40 truncate text-sm font-medium sm:inline">
            {me.data.display_name}
          </span>
          <ChevronDown
            className="size-3.5 text-subtle-foreground"
            aria-hidden
          />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="min-w-52">
          <DropdownMenuLabel>{me.data.email}</DropdownMenuLabel>
          <DropdownMenuItem asChild>
            <Link href="/profile">
              <User aria-hidden />
              Profile
            </Link>
          </DropdownMenuItem>
          <DropdownMenuItem asChild>
            <Link href="/profile#password-title">
              <KeyRound aria-hidden />
              Change password
            </Link>
          </DropdownMenuItem>
          <DropdownMenuSeparator />
          <DropdownMenuLabel>Theme</DropdownMenuLabel>
          <DropdownMenuRadioGroup
            value={theme}
            onValueChange={setTheme}
            aria-label="Theme"
          >
            {THEMES.map(([value, label]) => (
              <DropdownMenuRadioItem key={value} value={value}>
                {label}
              </DropdownMenuRadioItem>
            ))}
          </DropdownMenuRadioGroup>
          <DropdownMenuSeparator />
          <UpdateRow
            update={update}
            checking={checkUpdates.isPending || updates.isPending}
            checkedNow={checkUpdates.isSuccess || checkUpdates.isError}
            version={update?.current ?? apiVersion.data?.version}
            onRefresh={() => checkUpdates.mutate()}
          />
          <DropdownMenuSeparator />
          <DropdownMenuItem
            variant="danger"
            disabled={signOut.isPending}
            onSelect={() => signOut.mutate()}
          >
            <LogOut aria-hidden />
            Sign out
          </DropdownMenuItem>
        </DropdownMenuContent>
      </DropdownMenu>
    </>
  );
}
