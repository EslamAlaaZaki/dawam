"use client";

import { MessageCircle, TriangleAlert } from "lucide-react";

import { useScore } from "../api/score";
import { allows, type Workspace } from "../api/workspaces";
import { Button } from "../components/ui/button";
import {
  explainPrompt,
  failedCheckContext,
  type AssistantRequest,
} from "./assistantRequests";
import { plural } from "./checksParts";
import { Callout, linkClasses } from "./parts";

/**
 * The two Data Warehouse-wide KPI checks (a KPI has a description and links a measure) belong to
 * no Layer, so their failures show here, above the Data Warehouse's KPIs. Nothing shows while
 * they pass.
 */
export function KpiChecksCallout({
  workspace,
  onOpenKpi,
  onAsk,
}: {
  workspace: Workspace;
  /** Opens the KPI the failure is about. */
  onOpenKpi: (kpiId: string) => void;
  onAsk: (request: Omit<AssistantRequest, "nonce">) => void;
}) {
  const score = useScore(workspace.id);
  const canAsk =
    allows(workspace, "assistant.ask") && workspace.status !== "archived";
  const failed = (score.data?.failed_checks ?? []).filter(
    (c) => c.layer === "dw",
  );
  if (failed.length === 0) {
    return null;
  }
  return (
    <Callout
      tone="warning"
      icon={<TriangleAlert aria-hidden />}
      role="region"
      aria-label="KPI checks"
    >
      <b className="font-medium">
        {plural(failed.length, "KPI needs", "KPIs need")} attention
      </b>
      <ul className="flex flex-col gap-1.5">
        {failed.map((item) => (
          <li
            key={`${item.check_code}:${item.object_id}`}
            className="flex flex-wrap items-center gap-x-3 gap-y-1"
          >
            <span className="min-w-0 flex-1">
              <a
                href={`?${new URLSearchParams({ folder: "dw/kpis", kpi: item.object_id })}`}
                onClick={(event) => {
                  event.preventDefault();
                  onOpenKpi(item.object_id);
                }}
                className={linkClasses}
              >
                {item.object_name}
              </a>
              : <span className="text-muted-foreground">{item.message}</span>
            </span>
            {canAsk && (
              <Button
                type="button"
                size="sm"
                title="Asks the Assistant why this check failed"
                onClick={() =>
                  onAsk({
                    prompt: explainPrompt(item),
                    context: failedCheckContext(item),
                  })
                }
              >
                <MessageCircle aria-hidden />
                Explain
              </Button>
            )}
          </li>
        ))}
      </ul>
    </Callout>
  );
}
