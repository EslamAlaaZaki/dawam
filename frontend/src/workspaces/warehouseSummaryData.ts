import { useAiReviews } from "../api/aiReview";
import { useDwTables } from "../api/dwModel";
import { useCoverage } from "../api/mappings";
import { useScore } from "../api/score";
import { LAYERS } from "./summaryParts";

/** The four existing queries that describe the Layers on both warehouse summaries. */
export function useWarehouseSummary(workspaceId: string) {
  const staging = useDwTables(workspaceId, "staging");
  const core = useDwTables(workspaceId, "core");
  const mart = useDwTables(workspaceId, "mart");
  const coverage = useCoverage(workspaceId);
  const score = useScore(workspaceId);
  const reviews = useAiReviews(workspaceId);
  const tables = { staging, core, mart };

  const layers = LAYERS.map((layer) => ({
    layer,
    tables: tables[layer].data,
    mapped: coverage.data?.layers.find((item) => item.layer === layer)?.coverage,
  }));
  return {
    layers,
    tablesPending: Object.values(tables).some((query) => query.isPending),
    tablesError: Object.values(tables).find((query) => !query.data && query.error)?.error,
    score,
    reviews,
  };
}
