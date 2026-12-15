"use client";

import type { ComponentProps, ReactElement } from "react";

import { useWorkspaceAiSettings } from "../api/workspaceAi";
import { Button } from "../components/ui/button";
import { Tooltip, TooltipContent, TooltipTrigger } from "../components/ui/tooltip";

export const AI_OFF_REASON = "AI is off: this Workspace has no agent model.";
export const AI_RULES_ONLY = "AI is off: only the rules will run.";

export function useWorkspaceAiOff(workspaceId: string, fallback = false) {
  const settings = useWorkspaceAiSettings(workspaceId).data;
  return settings ? settings.agent_models.length === 0 : fallback;
}

/** Disabled controls need their own hover and focus target for the tooltip. */
export function AiOffTooltip({
  off,
  children,
}: {
  off: boolean;
  children: ReactElement;
}) {
  if (!off) return children;
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <span tabIndex={0} className="inline-flex rounded-md focus-visible:ring-2 focus-visible:ring-primary">
          {children}
        </span>
      </TooltipTrigger>
      <TooltipContent>{AI_OFF_REASON}</TooltipContent>
    </Tooltip>
  );
}

export function AiButton({
  off,
  disabled,
  ...props
}: ComponentProps<typeof Button> & { off: boolean }) {
  return (
    <AiOffTooltip off={off}>
      <Button {...props} disabled={off || disabled} />
    </AiOffTooltip>
  );
}
