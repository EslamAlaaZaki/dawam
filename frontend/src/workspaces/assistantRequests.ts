import type { PageContext } from "../api/assistant";
import type { FailedCheck } from "../api/score";

/** A question for the assistant, with the object it is about. */
export interface AssistantRequest {
  /** A new value each time, so the same question can be asked again. */
  nonce: number;
  prompt: string;
  context: PageContext;
}

export function explainPrompt(check: FailedCheck): string {
  return `Explain the failed check "${check.title}" on ${check.object_name}: what it measures, why it failed and the steps to fix it.`;
}

/** The page context a failed check hands the assistant: the check and the object at fault. */
export function failedCheckContext(check: FailedCheck): PageContext {
  return {
    type: "failed_check",
    id: check.object_id,
    label: `${check.check_code}: ${check.object_name}`,
  };
}
