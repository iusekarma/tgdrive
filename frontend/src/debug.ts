import { useQuery } from "@tanstack/react-query";

import { api } from "./api";

/** Whether the server runs with TGDRIVE_DEBUG, which shows storage internals
 * (chunk counts in Details, and the technical details page). False until known. */
export function useDebug(): boolean {
  const features = useQuery({ queryKey: ["features"], queryFn: api.features, staleTime: Infinity });
  return features.data?.debug ?? false;
}

/** The technical details page of a file or folder. */
export const debugPath = (drive: string, id: string) => `/d/${encodeURIComponent(drive)}/debug/${id}`;
