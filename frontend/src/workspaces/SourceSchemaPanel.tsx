"use client";

import { AiButton, useWorkspaceAiOff } from "./WorkspaceAiControls";
import { useQueryClient } from "@tanstack/react-query";
import {
  Activity,
  ChevronDown,
  Database,
  Download,
  FolderInput,
  History,
  ListPlus,
  RefreshCw,
} from "lucide-react";
import { useSearchParams } from "next/navigation";
import { useEffect, useState } from "react";

import {
  isRunning,
  useCatalogSuggestionJob,
  useCatalogSuggestions,
  useStartCatalogSuggestions,
  type CatalogStatus,
} from "../api/catalogSuggestions";
import { dataDictionaryUrl, useSaveDataDictionary } from "../api/files";
import { isActive, useJobs } from "../api/jobs";
import { useRelationshipsByStatus } from "../api/relationships";
import {
  tableProfilesKey,
  useImportStatus,
  useProfilingRuns,
  useStartProfiling,
} from "../api/profiling";
import {
  snapshotsKey,
  sourceSchemaKey,
  useSnapshots,
  useSourceSchema,
  useStartExtraction,
  type SnapshotSummary,
} from "../api/snapshots";
import type { SourceSystem } from "../api/systems";
import { allows, type Workspace } from "../api/workspaces";
import { Badge } from "../components/ui/badge";
import { Button } from "../components/ui/button";
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "../components/ui/dropdown-menu";
import { toast } from "../components/ui/sonner";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "../components/ui/tabs";
import { cn } from "../lib/utils";
import { DataCatalogReview } from "./DataCatalogReview";
import { FindRelationships, RelationshipReview } from "./RelationshipReview";
import { SchemaBrowser, Sep } from "./SchemaBrowser";
import { SnapshotDiffView } from "./SnapshotDiffView";
import {
  EmptyState,
  ErrorText,
  listCardClasses,
} from "./parts";
import { Loading } from "../shell/Loading";

/** A count and its noun, singular for one. */
function Counted({
  count,
  one,
  many,
}: {
  count: number;
  one: string;
  many: string;
}) {
  return (
    <span>
      <span className="font-medium text-foreground">{count}</span>{" "}
      {count === 1 ? one : many}
    </span>
  );
}

/** A Snapshot's counts, as the latest-Snapshot line and the Snapshot list show them. */
function SnapshotCounts({ snapshot }: { snapshot: SnapshotSummary }) {
  return (
    <>
      <Counted
        count={snapshot.schema_count}
        one="Database Schema"
        many="Database Schemas"
      />
      <Sep />
      <Counted
        count={snapshot.table_count}
        one="table and view"
        many="tables and views"
      />
      <Sep />
      <Counted count={snapshot.column_count} one="column" many="columns" />
      <Sep />
      <Counted count={snapshot.routine_count} one="routine" many="routines" />
    </>
  );
}


/**
 * The newest catalog suggestion run while it runs, or why it stopped. A finished run shows
 * nothing here: its pending suggestions are counted on the Data catalog tab.
 */
function CatalogJobStrip({
  job,
}: {
  job: NonNullable<ReturnType<typeof useCatalogSuggestionJob>["data"]>;
}) {
  const running = isRunning(job);
  return (
    <div
      role="status"
      aria-label="Catalog suggestions"
      className="flex flex-wrap items-center gap-2 rounded-md border border-border bg-surface-raised px-3 py-2 text-sm"
    >
      {running ? (
        <>
          <Badge variant="info">Running</Badge>
          <span>
            Suggesting descriptions and classifications
            <span className="ms-1 text-muted-foreground tabular-nums">{job.progress}%</span>
          </span>
        </>
      ) : (
        <>
          <Badge variant={job.status === "failed" ? "danger" : "neutral"}>
            {job.status === "failed" ? "Failed" : "Cancelled"}
          </Badge>
          {job.error && <span className="text-muted-foreground">{job.error}</span>}
        </>
      )}
    </div>
  );
}

/**
 * A Source System's Source Schema (spec stories 45, 46, 54-57): the latest Snapshot's
 * counts under the title with every Snapshot behind a toggle, the browser over the latest
 * Snapshot, and the diff between Snapshots. Owners and editors extract metadata from the
 * Connection, profile every table and view and find relationships, each as a background
 * job; the page refreshes once a job finishes. The Relationships tab reviews the inferred
 * relationships. The ER diagram links to Suggested (`?tab=relationships`), and the
 * Findings table links to Current (`?tab=relationships-current`).
 * Owners and editors who may ask the assistant also start the AI data catalog suggestions
 * (a background job). The Data catalog tab opens Current on a tab click and Suggested
 * from a finished job's notification (`?tab=data-catalog`).
 */
export function SourceSchemaPanel({
  workspace,
  system,
}: {
  workspace: Workspace;
  system: SourceSystem;
}) {
  const canExtract = allows(workspace, "source_system.extract");
  const snapshots = useSnapshots(workspace.id, system.id);
  const hasSnapshot = snapshots.isSuccess && snapshots.data.length > 0;
  const schema = useSourceSchema(workspace.id, system.id, hasSnapshot);
  const extract = useStartExtraction(workspace.id, system.id);
  const canSave = allows(workspace, "file.upload");
  const save = useSaveDataDictionary(workspace.id, system.id);
  const importStatus = useImportStatus(workspace.id, system.id);
  const profileAll = useStartProfiling(workspace.id, system.id);
  const runs = useProfilingRuns(workspace.id, system.id);
  const jobs = useJobs(workspace.id);
  const queryClient = useQueryClient();
  const [showSnapshots, setShowSnapshots] = useState(false);
  const requestedTab = useSearchParams().get("tab");
  const canReviewCatalog =
    workspace.status !== "archived" && allows(workspace, "source_schema.enhance");
  const canSuggestCatalog = canReviewCatalog && allows(workspace, "assistant.ask");
  const [tab, setTab] = useState(
    requestedTab === "relationships" || requestedTab === "relationships-current"
      ? "relationships"
      : requestedTab === "data-catalog" && canReviewCatalog
        ? "data-catalog"
        : "browse",
  );
  // Open Suggested for review links and Current for the Findings link or a tab click.
  const [relView, setRelView] = useState<"current" | "suggested">(
    requestedTab === "relationships" ? "suggested" : "current",
  );
  const [catalogStatus, setCatalogStatus] = useState<CatalogStatus>(
    requestedTab === "data-catalog" ? "pending" : "accepted",
  );
  const suggested = useRelationshipsByStatus(workspace.id, system.id, "suggested");
  const catalogJob = useCatalogSuggestionJob(
    workspace.id,
    system.id,
    hasSnapshot && canReviewCatalog,
  );
  const catalogPending = useCatalogSuggestions(
    workspace.id,
    system.id,
    "pending",
    null,
    hasSnapshot && canReviewCatalog,
  );
  const startCatalog = useStartCatalogSuggestions(workspace.id, system.id);
  const aiOff = useWorkspaceAiOff(workspace.id);
  const catalogRunning = isRunning(catalogJob.data) || startCatalog.isPending;
  const pendingCount = catalogPending.data?.counts.pending ?? 0;

  const startedId = extract.data?.job_id;
  const started = jobs.data?.items.find((job) => job.id === startedId);
  const finished = started != null && !isActive(started);
  useEffect(() => {
    if (finished) {
      void queryClient.invalidateQueries({
        queryKey: snapshotsKey(workspace.id, system.id),
      });
      void queryClient.invalidateQueries({
        queryKey: sourceSchemaKey(workspace.id, system.id),
      });
    }
  }, [finished, queryClient, workspace.id, system.id]);

  const unavailable =
    importStatus.data?.imported === true && !importStatus.data.has_connection;
  // Only owners switch top values, so only they choose; editors profile as each table is.
  const canSwitchTopN = allows(workspace, "source_table.top_n");
  const canProfile =
    allows(workspace, "source_system.profile") &&
    importStatus.isSuccess &&
    !unavailable;
  const present = (schema.data?.tables ?? []).filter(
    (t) => t.status == null || t.status === "present",
  );
  const latest = snapshots.data?.find((s) => s.is_latest);
  const refreshing = snapshots.isFetching || schema.isFetching;

  /** Reload what the page already shows; no query is added. */
  function refresh() {
    for (const queryKey of [
      snapshotsKey(workspace.id, system.id),
      sourceSchemaKey(workspace.id, system.id),
      tableProfilesKey(workspace.id, system.id),
    ]) {
      void queryClient.invalidateQueries({ queryKey });
    }
  }

  function startProfileAll(keepTopValues: boolean) {
    const tableIds = present.map((t) => t.id);
    profileAll.mutate(
      { tableIds, keepTopValues },
      {
        onSuccess: (job) => {
          runs.follow({ jobId: job.job_id, tableIds });
          toast.success(
            keepTopValues
              ? `Top values switched on. Profiling started for ${tableIds.length} tables and views. Follow it under Background jobs.`
              : `Profiling started for ${tableIds.length} tables and views. Follow it under Background jobs.`,
          );
        },
      },
    );
  }

  return (
    <section aria-labelledby="folder-title" className="flex flex-col gap-5">
      {/* Below xl the Snapshot line takes the full width and the buttons wrap under it, from the left. */}
      <header className="flex flex-col gap-4 border-b border-border pb-5 xl:flex-row xl:items-start">
        <div className="flex min-w-0 flex-1 flex-col gap-2">
          <h1
            id="folder-title"
            className="sr-only"
          >
            Source schema
          </h1>
          {hasSnapshot && (
            <div className="flex flex-wrap items-center gap-2 text-sm whitespace-nowrap text-muted-foreground tabular-nums">
              {latest && (
                <>
                  <Badge variant="accent">Latest</Badge>
                  <span>{new Date(latest.taken_at).toLocaleString()}</span>
                  <Sep />
                  <SnapshotCounts snapshot={latest} />
                  <Sep />
                </>
              )}
              <button
                type="button"
                aria-expanded={showSnapshots}
                aria-controls="snapshot-list"
                onClick={() => setShowSnapshots((shown) => !shown)}
                className="inline-flex cursor-pointer items-center gap-1 rounded-sm text-muted-foreground transition-colors hover:text-foreground [&_svg]:size-3.5"
              >
                <History aria-hidden />
                {snapshots.data.length === 1
                  ? "1 snapshot"
                  : `${snapshots.data.length} snapshots`}
                <ChevronDown
                  aria-hidden
                  className={cn(
                    "transition-transform",
                    showSnapshots && "rotate-180",
                  )}
                />
              </button>
            </div>
          )}
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Button
            type="button"
            variant="ghost"
            size="icon"
            aria-label="Refresh"
            title="Refresh the Snapshots, the Source Schema and the profiles"
            onClick={refresh}
          >
            <RefreshCw
              aria-hidden
              className={cn(refreshing && "motion-safe:animate-spin")}
            />
          </Button>
          {hasSnapshot && (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button type="button">
                  <Download aria-hidden />
                  Data dictionary
                  <ChevronDown aria-hidden className="text-subtle-foreground" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="min-w-48">
                <DropdownMenuItem asChild>
                  <a href={dataDictionaryUrl(workspace.id, system.id)} download>
                    <Download aria-hidden />
                    Download (XLSX)
                  </a>
                </DropdownMenuItem>
                {canSave && (
                  <DropdownMenuItem
                    disabled={save.isPending}
                    onSelect={() =>
                      save.mutate(undefined, {
                        onSuccess: (file) =>
                          toast.success(`Saved ${file.name} to the file area.`),
                      })
                    }
                  >
                    <FolderInput aria-hidden />
                    Save to files
                  </DropdownMenuItem>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
          )}
          {hasSnapshot && canSuggestCatalog && (
            <AiButton
              off={aiOff}
              type="button"
              disabled={catalogRunning}
              onClick={() =>
                startCatalog.mutate(undefined, {
                  onSuccess: () =>
                    toast.success(
                      "Suggesting catalog entries. Follow it under Background jobs.",
                    ),
                })
              }
            >
              <ListPlus aria-hidden />
              Suggest catalog entries
            </AiButton>
          )}
          {canProfile && present.length > 0 && canSwitchTopN && (
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button type="button" disabled={profileAll.isPending}>
                  <Activity aria-hidden />
                  Profile all tables
                  <ChevronDown aria-hidden className="text-subtle-foreground" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end" className="min-w-48">
                <DropdownMenuItem onSelect={() => startProfileAll(true)}>
                  <Activity aria-hidden />
                  With top values
                </DropdownMenuItem>
                <DropdownMenuItem onSelect={() => startProfileAll(false)}>
                  <Activity aria-hidden />
                  Without top values
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          )}
          {canProfile && present.length > 0 && !canSwitchTopN && (
            <Button
              type="button"
              disabled={profileAll.isPending}
              onClick={() => startProfileAll(false)}
            >
              <Activity aria-hidden />
              Profile all tables
            </Button>
          )}
          {hasSnapshot && (
            <FindRelationships
              workspace={workspace}
              systemId={system.id}
              onStarted={() => {
                setRelView("suggested");
                setTab("relationships");
              }}
            />
          )}
          {canExtract && (
            <Button
              type="button"
              variant="primary"
              disabled={extract.isPending}
              onClick={() =>
                extract.mutate(undefined, {
                  onSuccess: () =>
                    toast.success(
                      "Extraction started. Follow it under Background jobs; a new Snapshot appears here only if something changed.",
                    ),
                })
              }
            >
              <Database aria-hidden />
              Extract metadata
            </Button>
          )}
        </div>
      </header>
      {extract.isError && <ErrorText>{extract.error.message}</ErrorText>}
      {save.isError && <ErrorText>{save.error.message}</ErrorText>}
      {profileAll.isError && <ErrorText>{profileAll.error.message}</ErrorText>}
      {startCatalog.isError && <ErrorText>{startCatalog.error.message}</ErrorText>}
      {hasSnapshot &&
        canReviewCatalog &&
        catalogJob.data &&
        catalogJob.data.status !== "succeeded" && <CatalogJobStrip job={catalogJob.data} />}
      {hasSnapshot && showSnapshots && (
        <ul
          id="snapshot-list"
          aria-label="Snapshots"
          className={`${listCardClasses} [&_li]:flex [&_li]:flex-wrap [&_li]:items-center [&_li]:gap-2 [&_li]:px-3 [&_li]:py-2 [&_li]:text-sm [&_li]:tabular-nums`}
        >
          {snapshots.data.map((snapshot) => (
            <li key={snapshot.id}>
              <span className="text-foreground">
                {new Date(snapshot.taken_at).toLocaleString()}
              </span>
              {snapshot.is_latest && <Badge variant="accent">Latest</Badge>}
              <span className="flex flex-wrap items-center gap-2 text-muted-foreground">
                <SnapshotCounts snapshot={snapshot} />
              </span>
            </li>
          ))}
        </ul>
      )}
      {snapshots.isPending && <Loading className="p-0" />}
      {snapshots.isError && (
        <ErrorText>
          Could not load the Snapshots: {snapshots.error.message}
        </ErrorText>
      )}
      {snapshots.isSuccess && snapshots.data.length === 0 && (
        <EmptyState>
          No Snapshot yet. Extract metadata from the Connection.
        </EmptyState>
      )}
      {hasSnapshot ? (
        <Tabs
          value={tab}
          onValueChange={(value) => {
            setRelView("current");
            setCatalogStatus("accepted");
            setTab(value);
          }}
          className="gap-5"
        >
          <TabsList className="px-0" aria-label="Source schema">
            <TabsTrigger value="browse">Tables and routines</TabsTrigger>
            <TabsTrigger value="relationships">
              Relationships
              {suggested.data && suggested.data.length > 0 && (
                <Badge
                  variant="accent"
                  className="ms-1.5 tabular-nums"
                  title={`${suggested.data.length} suggested ${suggested.data.length === 1 ? "relationship" : "relationships"} to review`}
                >
                  {suggested.data.length} to review
                </Badge>
              )}
            </TabsTrigger>
            {canReviewCatalog && (
              <TabsTrigger value="data-catalog">
                Data catalog
                {pendingCount > 0 && (
                  <Badge
                    variant="accent"
                    className="ms-1.5 tabular-nums"
                    title={`${pendingCount} data catalog ${pendingCount === 1 ? "suggestion" : "suggestions"} to review`}
                  >
                    {pendingCount}
                  </Badge>
                )}
              </TabsTrigger>
            )}
          </TabsList>
          {/* Kept mounted, so the browser keeps its place while the review is open. */}
          <TabsContent
            value="browse"
            forceMount
            className="flex flex-col gap-5 data-[state=inactive]:hidden"
          >
            <SchemaBrowser
              workspace={workspace}
              systemId={system.id}
              profiling={runs.profiling}
              onProfilingStarted={runs.follow}
            />
            <SnapshotDiffView
              key={snapshots.data.map((s) => s.id).join()}
              workspaceId={workspace.id}
              systemId={system.id}
              snapshots={snapshots.data}
            />
          </TabsContent>
          <TabsContent value="relationships">
            <RelationshipReview
              key={relView}
              workspace={workspace}
              systemId={system.id}
              initialView={relView}
            />
          </TabsContent>
          {canReviewCatalog && (
            <TabsContent value="data-catalog">
              <DataCatalogReview
                key={catalogStatus}
                workspace={workspace}
                systemId={system.id}
                tables={present}
                initialStatus={catalogStatus}
              />
            </TabsContent>
          )}
        </Tabs>
      ) : (
        snapshots.isSuccess && (
          <SnapshotDiffView
            key={snapshots.data.map((s) => s.id).join()}
            workspaceId={workspace.id}
            systemId={system.id}
            snapshots={snapshots.data}
          />
        )
      )}
    </section>
  );
}
