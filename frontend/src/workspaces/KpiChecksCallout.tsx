"use client";

import { TriangleAlert } from "lucide-react";

import { useKpiCoverage } from "../api/kpis";
import type { Workspace } from "../api/workspaces";
import { Callout, linkClasses } from "./parts";

/**
 * One line above the Data Warehouse's KPIs: how many KPIs fail a KPI check, and why. The list
 * of KPIs is on the KPI Checks page. Nothing shows while every KPI passes.
 */
export function KpiChecksCallout({
  workspace,
  onOpenChecks,
}: {
  workspace: Workspace;
  onOpenChecks: () => void;
}) {
  const coverage = useKpiCoverage(workspace.id);
  const count = (state: string) =>
    (coverage.data ?? []).filter((k) => k.state === state).length;
  const parts = [
    [count("not_linked"), "not linked"],
    [count("needs_data"), "can't be computed yet"],
    [count("needs_mapping"), "need mapping"],
  ] as const;
  const failing = parts.reduce((n, [part]) => n + part, 0);
  if (failing === 0) {
    return null;
  }
  return (
    <Callout
      tone="warning"
      icon={<TriangleAlert aria-hidden />}
      role="region"
      aria-label="KPI checks"
    >
      <span>
        <b className="font-medium">
          {failing} {failing === 1 ? "KPI fails" : "KPIs fail"} a check
        </b>
        :{" "}
        {parts
          .filter(([n]) => n > 0)
          .map(([n, text]) => `${n} ${text}`)
          .join(", ")}
        .{" "}
        <a
          href={`?${new URLSearchParams({ folder: "dw/kpis/checks" })}`}
          onClick={(event) => {
            event.preventDefault();
            onOpenChecks();
          }}
          className={linkClasses}
        >
          Open KPI Checks
        </a>
      </span>
    </Callout>
  );
}
