import { useMutation, useQueryClient } from "@tanstack/react-query";

import { ApiError } from "./client";
import { useApiClient } from "./context";

/** A delete changes the model and systems: refetch the Workspace's data. */
function useRefreshWorkspace(workspaceId: string) {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: ["workspace", workspaceId] });
}

/** Soft-delete a Source System (owners only). */
export function useDeleteSourceSystem(workspaceId: string, systemId: string) {
  const client = useApiClient();
  const refresh = useRefreshWorkspace(workspaceId);
  return useMutation({
    mutationFn: async () => {
      const { error, response } = await client.DELETE(
        "/api/v1/workspaces/{workspace_id}/systems/{system_id}",
        { params: { path: { workspace_id: workspaceId, system_id: systemId } } },
      );
      if (error) {
        throw new ApiError(response.status, error.error);
      }
    },
    onSuccess: refresh,
  });
}
