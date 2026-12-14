"use client";

import { type FormEvent } from "react";

import { SettingsCard } from "../admin/SettingsSection";
import { ApiError } from "../api/client";
import { allows, useUpdateWorkspace, type Workspace } from "../api/workspaces";
import { Button } from "../components/ui/button";
import { toast } from "../components/ui/sonner";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/ui/tabs";
import { AiPrivacyPanel } from "./AiPrivacyPanel";
import { AiSettingsPanel } from "./AiSettingsPanel";
import { DetailsFields, readDetails } from "./DetailsFields";
import { DocumentAiPanel } from "./DocumentAiPanel";
import { MembersPanel } from "./MembersPanel";
import { SettingsCardHeading } from "./SettingsCardParts";
import { DetailList, ErrorText, Hint } from "./parts";

const sections = [
  ["general", "General"],
  ["members", "Members"],
  ["ai-models", "AI models"],
  ["ai-privacy", "AI privacy"],
  ["rag", "RAG settings"],
] as const;

/** Every member can open Settings; editing follows the Workspace permissions. */
export function WorkspaceSettingsPage({
  workspace,
  reload,
}: {
  workspace: Workspace;
  reload: () => void;
}) {
  return (
    <section aria-labelledby="workspace-settings-title" className="flex flex-col gap-5">
      <div>
        <h2 id="workspace-settings-title" className="text-base font-semibold">Settings</h2>
        <p className="mt-0.5 text-muted-foreground">
          This Workspace&apos;s details, its members, the AI models it uses, what they
          may see, and how its documents are searched.
        </p>
      </div>
      <Tabs defaultValue="general" className="gap-5">
        <TabsList
          aria-label="Settings sections"
          className="w-full flex-wrap justify-start gap-x-5 gap-y-0 px-0"
        >
          {sections.map(([id, label]) => (
            <TabsTrigger
              key={id}
              value={id}
              className="py-2 font-normal whitespace-nowrap data-[state=active]:font-medium"
            >
              {label}
            </TabsTrigger>
          ))}
        </TabsList>
        <TabsContent value="general">
          <WorkspaceDetails workspace={workspace} reload={reload} />
        </TabsContent>
        <TabsContent value="members">
          <MembersPanel workspace={workspace} />
        </TabsContent>
        <TabsContent value="ai-models">
          <AiSettingsPanel workspace={workspace} />
        </TabsContent>
        <TabsContent value="ai-privacy">
          <AiPrivacyPanel workspace={workspace} />
        </TabsContent>
        <TabsContent value="rag">
          <DocumentAiPanel workspace={workspace} />
        </TabsContent>
      </Tabs>
    </section>
  );
}

function WorkspaceDetails({
  workspace,
  reload,
}: {
  workspace: Workspace;
  reload: () => void;
}) {
  const update = useUpdateWorkspace(workspace.id);
  const heading = (
    <SettingsCardHeading
      id="details-title"
      title="Details"
      description="What every member sees on the Workspaces page and in this Workspace."
    />
  );

  if (!allows(workspace, "workspace.edit")) {
    return (
      <section aria-labelledby="details-title">
        <SettingsCard>
          {heading}
          <div className="flex flex-col gap-4 p-5">
            <DetailList>
              <dt>Name</dt>
              <dd>{workspace.name}</dd>
              <dt>Description</dt>
              <dd>{workspace.description || "—"}</dd>
              <dt>Business domain</dt>
              <dd>{workspace.domain || "—"}</dd>
            </DetailList>
            <Hint>
              {workspace.status === "archived"
                ? "This Workspace is archived, so its details cannot be edited."
                : "Only owners can edit these details."}
            </Hint>
          </div>
        </SettingsCard>
      </section>
    );
  }

  const conflict = update.error instanceof ApiError && update.error.status === 409;

  function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    // The form remounts on the new version, so a callback on mutate() would be dropped.
    update
      .mutateAsync({
        version: workspace.version,
        ...readDetails(event.currentTarget),
      })
      .then(
        () => toast.success("Saved."),
        () => {},
      );
  }

  return (
    // A new version (saved, or reloaded) refills the inputs.
    <form key={workspace.version} onSubmit={onSubmit} aria-labelledby="details-title">
      <SettingsCard
        footer={
          <Button className="ms-auto" type="submit" variant="primary" disabled={update.isPending}>
            Save
          </Button>
        }
      >
        {heading}
        <div className="flex max-w-3xl flex-col gap-4 p-5 [&_input]:h-9">
          <DetailsFields initial={workspace} />
          {conflict ? (
            <div className="flex flex-col items-start gap-2 text-danger-strong" role="alert">
              <p>
                Someone else changed this Workspace since you opened it. Reload it
                to see their changes, then edit again.
              </p>
              <Button
                type="button"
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
        </div>
      </SettingsCard>
    </form>
  );
}
