"use client";

import { useEffect, useState } from "react";

import { useSourceSummary, type SourceSummary } from "../api/sourceSummary";
import type { SourceSystem } from "../api/systems";
import { Badge } from "../components/ui/badge";
import { countText, type AttentionItem, type SummaryDestination } from "./summaryParts";

type OpenFolder = (folder: string, tab?: string) => void;

export function sourceDestination(
  system: SourceSystem,
  page: { slug: string; label: string; tab?: string },
  onOpen: OpenFolder,
): SummaryDestination {
  const folder = `systems/${system.id}/${page.slug}`;
  return { folder, label: page.label, tab: page.tab, onOpen: () => onOpen(folder, page.tab) };
}

export const SOURCE_SCHEMA = { slug: "source-schema", label: "Source schema" };
export const RELATIONSHIPS = { ...SOURCE_SCHEMA, tab: "relationships" };
export const CURRENT_RELATIONSHIPS = { ...SOURCE_SCHEMA, tab: "relationships-current" };
export const PII = { slug: "pii", label: "PII" };
export const PROFILING = { slug: "profiling", label: "Profiling" };

export const toReview = (summary: SourceSummary) => summary.relationships_to_review + summary.pii_to_review;

export function ReviewCount({ count }: { count: number }) {
  return count > 0 ? <Badge variant="warning" dot>{countText(count)}</Badge> : "0";
}

type SourceLoad = { summary: SourceSummary | undefined; error: Error | null };

/** Use the existing summary query for each system so the two lists share its cache and invalidations. */
export function SourceSummaries({
  workspaceId,
  systems,
  children,
}: {
  workspaceId: string;
  systems: readonly SourceSystem[];
  children: (summaries: SourceLoad[]) => React.ReactNode;
}) {
  const [bySystem, setBySystem] = useState<Record<string, SourceLoad>>({});
  return (
    <>
      {systems.map((system) => (
        <SourceSummaryQuery key={system.id} workspaceId={workspaceId} systemId={system.id} onResult={setBySystem} />
      ))}
      {children(systems.map((system) => bySystem[system.id] ?? { summary: undefined, error: null }))}
    </>
  );
}

function SourceSummaryQuery({
  workspaceId,
  systemId,
  onResult,
}: {
  workspaceId: string;
  systemId: string;
  onResult: React.Dispatch<React.SetStateAction<Record<string, SourceLoad>>>;
}) {
  const { data, error } = useSourceSummary(workspaceId, systemId);
  useEffect(() => {
    onResult((previous) => ({ ...previous, [systemId]: { summary: data, error } }));
  }, [data, error, onResult, systemId]);
  return null;
}

/** Source review work uses the same tab and folder links in each summary. */
export function sourceAttention(
  system: SourceSystem,
  summary: SourceSummary | undefined,
  onOpen: OpenFolder,
  scope: "system" | "systems" | "workspace",
): AttentionItem[] {
  if (!summary) return [];
  const items: AttentionItem[] = [];
  function add(key: string, text: string, page: Parameters<typeof sourceDestination>[1], review = false) {
    items.push({
      key: `${system.id}-${key}`,
      label: review ? "To review" : "Info",
      variant: review ? "warning" : "neutral",
      rank: review ? 1 : 2,
      text,
      where: scope === "system" ? page.label : `${system.name} · ${page.label}`,
      to: sourceDestination(system, page, onOpen),
    });
  }
  if (!summary.has_snapshot) {
    if (scope === "systems") add("snapshot", "No schema snapshot yet: extract or import one to see its numbers", SOURCE_SCHEMA);
    return items;
  }

  const relationships = summary.relationships_to_review;
  const pii = summary.pii_to_review;
  if (relationships > 0) {
    add("relationships", `${countText(relationships)} ${relationships === 1 ? "relationship" : "relationships"} found, not reviewed yet`, RELATIONSHIPS, true);
  }
  if (pii > 0) {
    add("pii", `${countText(pii)} PII ${pii === 1 ? "column" : "columns"} found, not reviewed yet`, PII, true);
  }
  if (scope === "system") {
    const notProfiled = summary.table_count - summary.profiled_tables;
    const notDocumented = summary.table_count - summary.documented_tables;
    if (notProfiled > 0) {
      add("profiling", `${countText(notProfiled)} ${notProfiled === 1 ? "table" : "tables"} not profiled yet`, PROFILING);
    }
    if (notDocumented > 0) {
      add("documentation", `${countText(notDocumented)} ${notDocumented === 1 ? "table" : "tables"} without a description`, SOURCE_SCHEMA);
    }
  }
  return items;
}
