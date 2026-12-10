import type { AiReviewFinding } from "../api/aiReview";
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

export function aiReviewPrompt(finding: AiReviewFinding): string {
  return `Explain this AI review finding and how to fix it: ${finding.title}`;
}

/** The page context an AI review finding hands the assistant: `<review id>:<finding index>`. */
export function aiReviewFindingContext(
  reviewId: string,
  index: number,
  finding: AiReviewFinding,
): PageContext {
  return {
    type: "ai_review_finding",
    id: `${reviewId}:${index}`,
    label: finding.title.slice(0, 200),
  };
}
