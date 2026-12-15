"use client";

import { Check, Copy, TriangleAlert } from "lucide-react";
import { useState } from "react";

import {
  useDismissUndeliveredLink,
  useUndeliveredLinks,
  type UndeliveredLink,
} from "../api/mail";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import { Input } from "../components/ui/input";
import { relativeTime } from "../lib/relativeTime";
import { Loading } from "../shell/Loading";
import { EmptyState, ErrorText } from "./parts";
import { SettingsPageHeading } from "./SettingsSection";

const PURPOSES: Record<string, string> = {
  password_reset: "Password reset",
  invitation: "Invitation",
};

const REASONS: Record<UndeliveredLink["reason"], string> = {
  smtp_not_configured: "SMTP is off",
  smtp_failed: "Sending failed",
};

export function UndeliveredLinksPage() {
  const links = useUndeliveredLinks();
  if (links.isPending) {
    return <Loading />;
  }
  if (links.isError) {
    return (
      <ErrorText>Could not load the links: {links.error.message}</ErrorText>
    );
  }
  return (
    <section className="flex max-w-238 flex-col gap-6">
      <SettingsPageHeading
        title="Links to share"
        description="Links DAWAM could not email. A link leaves this list when it expires."
      />
      {links.data.length === 0 ? (
        <EmptyState>There are no links to share.</EmptyState>
      ) : (
        <>
          <p className="flex gap-2.5 rounded-pill border border-warning/20 bg-warning-subtle px-4 py-3 text-warning-strong">
            <TriangleAlert aria-hidden="true" className="mt-0.5 size-4 shrink-0" />
            <span>
              Pass each link to its recipient only, through a channel you trust:
              whoever has a link can use it.
            </span>
          </p>
          <ul className="divide-y divide-border overflow-hidden rounded-pill border border-border bg-surface-raised">
            {links.data.map((link) => (
              <LinkItem key={link.id} link={link} />
            ))}
          </ul>
        </>
      )}
    </section>
  );
}

function LinkItem({ link }: { link: UndeliveredLink }) {
  const dismiss = useDismissUndeliveredLink();
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(link.url);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  return (
    <li
      className="flex flex-col gap-2.5 p-4"
      aria-label={`Link for ${link.recipient}`}
    >
      <div className="flex flex-wrap items-center gap-x-2.5 gap-y-1.5">
        <strong className="font-semibold">{PURPOSES[link.purpose] ?? link.purpose}</strong>
        <span className="text-muted-foreground">for {link.recipient}</span>
        <Badge
          variant={link.reason === "smtp_not_configured" ? "warning" : "danger"}
          className="ms-auto"
        >
          {REASONS[link.reason]}
        </Badge>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Input
          readOnly
          value={link.url}
          className="h-8 flex-1 border-border bg-surface font-mono text-xs text-muted-foreground"
          aria-label="Link"
          onFocus={(e) => e.target.select()}
        />
        <Button
          type="button"
          variant="secondary"
          className={copied ? "text-success-strong" : undefined}
          onClick={copy}
        >
          {copied ? <Check aria-hidden="true" /> : <Copy aria-hidden="true" />}
          {copied ? "Copied" : "Copy link"}
        </Button>
        <Button
          type="button"
          variant="ghost"
          onClick={() => dismiss.mutate(link.id)}
          disabled={dismiss.isPending}
        >
          Remove
        </Button>
      </div>
      <p className="text-xs text-subtle-foreground">
        Created <time dateTime={link.created_at}>{relativeTime(link.created_at)}</time>
        {" · expires "}
        <time dateTime={link.expires_at}>{relativeTime(link.expires_at)}</time>
      </p>
      {dismiss.isError && <ErrorText>{dismiss.error.message}</ErrorText>}
    </li>
  );
}
