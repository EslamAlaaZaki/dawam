"use client";

import { useState, type FormEvent, type ReactNode } from "react";

import { SettingsCard } from "../admin/SettingsSection";
import { ApiError } from "../api/client";
import {
  useSetWorkspaceAiSettings,
  useWorkspaceAiSettings,
  type WorkspaceAiSettings,
} from "../api/workspaceAi";
import { allows, type Workspace } from "../api/workspaces";
import { Badge } from "../components/ui/badge";
import { ConfirmDialog } from "../components/entity/ConfirmDialog";
import { Button } from "../components/ui/button";
import { toast } from "../components/ui/sonner";
import { Switch } from "../components/ui/switch";
import { Loading } from "../shell/Loading";
import { SettingsCardHeading } from "./SettingsCardParts";
import { ErrorText, Hint } from "./parts";

type Kind = "share_profiles" | "share_documents" | "share_samples";
type Shared = Record<Kind, boolean>;

const METADATA_TEXT = "Table and column names, types and keys.";

/** What an owner may let the AI see besides metadata, each an independent choice. */
const KINDS: { key: Kind; label: string; noun: string; text: string }[] = [
  {
    key: "share_profiles",
    label: "Profile statistics",
    noun: "profile statistics",
    text: "Null rates, ranges and value distributions of columns.",
  },
  {
    key: "share_documents",
    label: "Documents",
    noun: "documents",
    text: "The text of uploaded documents, for search and answers. Documents already uploaded are indexed again in the background.",
  },
  {
    key: "share_samples",
    label: "Sample rows",
    noun: "sample rows",
    text: "Rows and most frequent values from the source data, and read-only queries against it.",
  },
];

/**
 * What the AI may see (spec, AI data exposure): metadata is always shared; profile
 * statistics, documents and sample rows are three independent opt-ins, off for a new
 * Workspace. Every member sees them; owners of an active Workspace change them.
 */
export function AiPrivacyPanel({ workspace }: { workspace: Workspace }) {
  const settings = useWorkspaceAiSettings(workspace.id);
  if (settings.isPending) {
    return <Loading />;
  }
  if (settings.isError) {
    return (
      <Hint>Could not load the AI privacy settings: {settings.error.message}</Hint>
    );
  }
  return allows(workspace, "workspace.edit") &&
    workspace.status === "active" ? (
    <OwnerForm workspaceId={workspace.id} settings={settings.data} />
  ) : (
    <section aria-labelledby="ai-privacy-title">
      <SettingsCard>
        <PrivacyRows>
          {KINDS.map((k) => {
            const shared = settings.data[k.key];
            return (
              <Row key={k.key} label={k.label} text={k.text}>
                <Badge variant={shared ? "success" : "neutral"} dot>
                  {shared ? "Shared" : "Not shared"}
                </Badge>
              </Row>
            );
          })}
        </PrivacyRows>
        <Hint className="border-t border-border px-5 py-3">
          {workspace.status === "active"
            ? "Only owners can change what the AI may see."
            : "The Workspace is archived, so what the AI may see cannot change."}
        </Hint>
      </SettingsCard>
    </section>
  );
}

function PrivacyRows({ children }: { children: ReactNode }) {
  return (
    <>
      <SettingsCardHeading
        id="ai-privacy-title"
        title="What the models may see"
        description="For every model role. Metadata is always shared; the rest is off until you turn it on. Turning one on asks first."
      />
      <ul className="divide-y divide-border">
        <Row label="Metadata" text={METADATA_TEXT}>
          <Badge variant="neutral">Always shared</Badge>
        </Row>
        {children}
      </ul>
    </>
  );
}

function Row({ label, text, children }: { label: string; text: string; children: ReactNode }) {
  return (
    <li className="flex items-center justify-between gap-4 px-5 py-3">
      <div className="min-w-0">
        <p className="font-medium">{label}</p>
        <Hint className="mt-0.5">{text}</Hint>
      </div>
      {children}
    </li>
  );
}

function OwnerForm({
  workspaceId,
  settings,
}: {
  workspaceId: string;
  settings: WorkspaceAiSettings;
}) {
  const save = useSetWorkspaceAiSettings(workspaceId);
  const [shared, setShared] = useState<Shared>({
    share_profiles: settings.share_profiles,
    share_documents: settings.share_documents,
    share_samples: settings.share_samples,
  });
  const [asking, setAsking] = useState<Kind | null>(null);
  const asked = KINDS.find((k) => k.key === asking);

  function toggle(kind: Kind) {
    if (shared[kind]) {
      setShared({ ...shared, [kind]: false });
    } else {
      // Turning one on sends more data to the models, so it asks first.
      setAsking(kind);
    }
  }

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    save
      .mutateAsync({ internal_only: settings.internal_only, ...shared })
      .then(
        () => toast.success("Saved."),
        () => {},
      );
  }

  return (
    <form onSubmit={onSubmit} aria-labelledby="ai-privacy-title">
      <SettingsCard
        footer={
          <Button className="ms-auto" type="submit" variant="primary" disabled={save.isPending}>
            Save
          </Button>
        }
      >
        <PrivacyRows>
          {KINDS.map((k) => (
            <Row key={k.key} label={k.label} text={k.text}>
              <Switch
                aria-label={k.label}
                className="shrink-0"
                checked={shared[k.key]}
                onCheckedChange={() => toggle(k.key)}
              />
            </Row>
          ))}
        </PrivacyRows>
        {save.isError && (
          <div className="border-t border-border px-5 py-3">
            <ErrorText>
              {save.error instanceof ApiError ? save.error.message : "Could not save."}
            </ErrorText>
          </div>
        )}
      </SettingsCard>
      <ConfirmDialog
        open={asking !== null}
        onOpenChange={(open) => !open && setAsking(null)}
        title={`Share ${asked?.noun ?? ""} with the AI?`}
        description={`The models will see ${asked?.noun ?? ""} of this Workspace, including external providers unless the Workspace is internal-only. The change is saved with Save.`}
        confirmLabel="Turn on"
        onConfirm={() => {
          if (asking) {
            setShared({ ...shared, [asking]: true });
          }
          setAsking(null);
        }}
      />
    </form>
  );
}
