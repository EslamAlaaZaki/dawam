// The AI assistant's chat (spec stories 141, 144, 151, 152): conversations, answers that run
// in the background and stream over Server-Sent Events, stopping and retrying an answer.
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback } from "react";

import { ApiError } from "./client";
import { useApiClient } from "./context";
import type { components } from "./schema";

export type Conversation = components["schemas"]["ConversationOut"];
export type ConversationDetail = components["schemas"]["ConversationDetailOut"];
export type ChatMessage = components["schemas"]["MessageOut"];
export type Run = components["schemas"]["RunOut"];
export type Feedback = components["schemas"]["FeedbackOut"];
export type ToolCall = components["schemas"]["ToolCallOut"];
export type PageContext = components["schemas"]["PageContextIn"];
export type FoundFile = components["schemas"]["FoundFile"];
export type MentionedFile = components["schemas"]["MentionedFileOut"];

/** Workspace files whose path contains `term` (every file area), for the composer's @list.
 * Waits for `enabled`; keeps the previous list on screen while the next one loads. */
export function useSearchWorkspaceFiles(
  workspaceId: string,
  term: string,
  enabled: boolean,
) {
  const client = useApiClient();
  return useQuery({
    queryKey: ["workspace", workspaceId, "assistant", "files", term] as const,
    enabled,
    placeholderData: (previous) => previous,
    queryFn: async () => {
      const { data, error, response } = await client.GET(
        "/api/v1/workspaces/{workspace_id}/files/search",
        {
          params: {
            path: { workspace_id: workspaceId },
            query: { q: term, limit: 20 },
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

const conversationsKey = (workspaceId: string) =>
  ["workspace", workspaceId, "assistant", "conversations"] as const;
export const conversationKey = (workspaceId: string, conversationId: string) =>
  [...conversationsKey(workspaceId), conversationId] as const;

const ROOT = "/api/v1/workspaces/{workspace_id}/assistant/conversations";

/** While an answer runs somewhere in the list: how often the list looks again. */
const ANSWERING_POLL_MS = 5000;

/** The member's own conversations and those shared with the Workspace, newest first, each
 * with its `activity`; looked at again while one is answering. */
export function useConversations(workspaceId: string) {
  const client = useApiClient();
  return useQuery({
    queryKey: conversationsKey(workspaceId),
    refetchInterval: (query) =>
      query.state.data?.some((c) => c.activity === "answering")
        ? ANSWERING_POLL_MS
        : false,
    queryFn: async () => {
      const { data, error, response } = await client.GET(ROOT, {
        params: { path: { workspace_id: workspaceId } },
      });
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

export type SearchHit = components["schemas"]["ConversationSearchHit"];

/** Search the titles and messages (job summaries included) of the conversations the member
 * may read; waits for a non-blank term. */
export function useSearchConversations(workspaceId: string, term: string) {
  const client = useApiClient();
  return useQuery({
    queryKey: ["workspace", workspaceId, "assistant", "search", term] as const,
    enabled: term !== "",
    queryFn: async () => {
      const { data, error, response } = await client.GET(`${ROOT}/search`, {
        params: { path: { workspace_id: workspaceId }, query: { q: term } },
      });
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data.items;
    },
  });
}

export function useConversation(
  workspaceId: string,
  conversationId: string | null,
) {
  const client = useApiClient();
  return useQuery({
    queryKey: conversationKey(workspaceId, conversationId ?? ""),
    enabled: conversationId !== null,
    queryFn: async () => {
      const { data, error, response } = await client.GET(
        `${ROOT}/{conversation_id}`,
        {
          params: {
            path: {
              workspace_id: workspaceId,
              conversation_id: conversationId ?? "",
            },
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
  });
}

export function useCreateConversation(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async () => {
      const { data, error, response } = await client.POST(ROOT, {
        params: { path: { workspace_id: workspaceId } },
        body: { title: "" },
      });
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: conversationsKey(workspaceId),
      }),
  });
}

/** Share a conversation with the Workspace's members, or stop sharing it. */
export function useShareConversation(
  workspaceId: string,
  conversationId: string,
) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (shared: boolean) => {
      const { data, error, response } = await client.PATCH(
        `${ROOT}/{conversation_id}`,
        {
          params: {
            path: {
              workspace_id: workspaceId,
              conversation_id: conversationId,
            },
          },
          body: { shared_with_workspace: shared },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: conversationsKey(workspaceId),
      }),
  });
}

/** Delete a conversation the member started; it is gone for every member. */
export function useDeleteConversation(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (conversationId: string) => {
      const { error, response } = await client.DELETE(
        `${ROOT}/{conversation_id}`,
        {
          params: {
            path: {
              workspace_id: workspaceId,
              conversation_id: conversationId,
            },
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: conversationsKey(workspaceId),
      }),
  });
}

export function useStopResponse(workspaceId: string) {
  const client = useApiClient();
  return useMutation({
    mutationFn: async (conversationId: string) => {
      const { error, response } = await client.POST(
        `${ROOT}/{conversation_id}/stop`,
        {
          params: {
            path: {
              workspace_id: workspaceId,
              conversation_id: conversationId,
            },
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
  });
}

/** Rate an answer up or down with an optional comment; rating again replaces the rating. */
export function useRateAnswer(workspaceId: string, conversationId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      runId: string;
      rating: "up" | "down";
      comment: string | null;
    }) => {
      const { data, error, response } = await client.PUT(
        `${ROOT}/{conversation_id}/runs/{run_id}/feedback`,
        {
          params: {
            path: {
              workspace_id: workspaceId,
              conversation_id: conversationId,
              run_id: input.runId,
            },
          },
          body: { rating: input.rating, comment: input.comment },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: conversationKey(workspaceId, conversationId),
      }),
  });
}

/** What the stream of an answer sends: every event so far, then each as it comes. */
export type AnswerEvent =
  | { type: "started"; runId: string; messageId: string }
  | { type: "text"; text: string }
  | { type: "reasoning"; text: string }
  /** A tool call starting: what the live step line shows. */
  | { type: "step"; name: string; arguments: Record<string, unknown> }
  | { type: "tool"; call: ToolCall }
  | {
      type: "done";
      run: Run;
      /** The model that answered; with `fellBack`, a fallback that took over. */
      modelId: string | null;
      fellBack: boolean;
      /** The conversation's pick is now `modelId` (an agent answer, never the light model's). */
      pickMoved: boolean;
    };

interface Frame {
  event: string;
  data: string;
}

/** Splits a Server-Sent Events text into complete frames, and the unfinished rest. */
export function splitFrames(buffer: string): { frames: Frame[]; rest: string } {
  const blocks = buffer.split("\n\n");
  const rest = blocks.pop() ?? "";
  const frames: Frame[] = [];
  for (const block of blocks) {
    let event = "message";
    const data: string[] = [];
    for (const line of block.split("\n")) {
      if (line.startsWith("event: ")) {
        event = line.slice("event: ".length);
      } else if (line.startsWith("data: ")) {
        data.push(line.slice("data: ".length));
      }
    }
    frames.push({ event, data: data.join("\n") });
  }
  return { frames, rest };
}

function toAnswerEvent({ event, data }: Frame): AnswerEvent | null {
  const body = JSON.parse(data);
  switch (event) {
    case "started":
      return { type: "started", runId: body.run_id, messageId: body.message_id };
    case "text":
      return { type: "text", text: body.text };
    case "reasoning":
      return { type: "reasoning", text: body.text };
    case "step":
      return { type: "step", name: body.name, arguments: body.arguments ?? {} };
    case "tool":
      return { type: "tool", call: body };
    case "done":
      return {
        type: "done",
        run: body.run,
        modelId: body.model_id ?? null,
        fellBack: body.fell_back === true,
        pickMoved: body.pick_moved === true,
      };
    default:
      return null;
  }
}

/**
 * Ask the assistant. The answer starts in the background and is read with
 * `useStreamAnswer`; refusals (archived Workspace, a run already going) are thrown as
 * `ApiError`.
 */
export function useSendMessage(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (input: {
      conversationId: string;
      content: string;
      context?: PageContext;
      /** The model to answer with; omitted: the conversation's last pick. */
      modelId?: string;
      /** The reasoning effort; omitted: the conversation's last pick, else medium. */
      effort?: "low" | "medium" | "high";
      /** The Workspace files @mentioned in `content`. */
      fileIds?: string[];
    }) => {
      const { data, error, response } = await client.POST(
        `${ROOT}/{conversation_id}/messages`,
        {
          params: {
            path: {
              workspace_id: workspaceId,
              conversation_id: input.conversationId,
            },
          },
          body: {
            content: input.content,
            context: input.context ?? null,
            model_id: input.modelId ?? null,
            effort: input.effort ?? null,
            file_ids: input.fileIds ?? [],
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    // The message (and its running run) shows in the thread; the list marks it answering.
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: conversationsKey(workspaceId) }),
  });
}

/** Ask the last message again when its answer failed or was interrupted. */
export function useRetryAnswer(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: async (conversationId: string) => {
      const { data, error, response } = await client.POST(
        `${ROOT}/{conversation_id}/retry`,
        {
          params: {
            path: {
              workspace_id: workspaceId,
              conversation_id: conversationId,
            },
          },
        },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
      return data;
    },
    // The message (and its running run) shows in the thread; the list marks it answering.
    onSuccess: () =>
      queryClient.invalidateQueries({ queryKey: conversationsKey(workspaceId) }),
  });
}

/**
 * Follows a conversation's answer: every event so far, then each as it comes, until `done`
 * or `signal` aborts. Closing it leaves the answer running. Once it ends, the conversation
 * and the list are fetched again. Resolves `true` when it is over for good (`done`, or the
 * stream was refused), `false` when the connection dropped mid-answer: follow it again.
 */
export function useStreamAnswer(workspaceId: string) {
  const client = useApiClient();
  const queryClient = useQueryClient();
  return useCallback(async (
    conversationId: string,
    onEvent: (event: AnswerEvent) => void,
    signal: AbortSignal,
  ): Promise<boolean> => {
    const refetch = () =>
      Promise.all([
        queryClient.invalidateQueries({
          queryKey: conversationKey(workspaceId, conversationId),
        }),
        queryClient.invalidateQueries({ queryKey: conversationsKey(workspaceId) }),
      ]);
    const follow = async (): Promise<boolean> => {
      const { response } = await client.GET(`${ROOT}/{conversation_id}/stream`, {
        params: {
          path: { workspace_id: workspaceId, conversation_id: conversationId },
        },
        parseAs: "stream",
        signal,
      });
      if (!response.ok || !response.body) {
        return true;
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let finished = false;
      for (;;) {
        const { done, value } = await reader.read();
        if (done) {
          return finished;
        }
        buffer += decoder.decode(value, { stream: true });
        const { frames, rest } = splitFrames(buffer);
        buffer = rest;
        for (const frame of frames) {
          const event = toAnswerEvent(frame);
          if (event) {
            finished ||= event.type === "done";
            onEvent(event);
          }
        }
      }
    };
    try {
      return await follow();
    } finally {
      if (!signal.aborted) {
        await refetch(); // ended or dropped: show what was saved meanwhile
      }
    }
  }, [client, queryClient, workspaceId]);
}
