import { create } from "zustand";
import { persist } from "zustand/middleware";

interface InvestigationUiState {
  selectedProjectByOrg: Record<string, string>;
  setSelectedProjectId: (orgId: string, projectId: string | null) => void;
  clearForOrg: (orgId: string) => void;
}

/**
 * Stores strictly client-side Investigation Workspace UI preferences (selected project per org).
 * Never caches credentials or authorization state.
 */
export const useInvestigationStore = create<InvestigationUiState>()(
  persist(
    (set) => ({
      selectedProjectByOrg: {},
      setSelectedProjectId: (orgId, projectId) =>
        set((state) => {
          const next = { ...state.selectedProjectByOrg };
          if (projectId) {
            next[orgId] = projectId;
          } else {
            delete next[orgId];
          }
          return { selectedProjectByOrg: next };
        }),
      clearForOrg: (orgId) =>
        set((state) => {
          const next = { ...state.selectedProjectByOrg };
          delete next[orgId];
          return { selectedProjectByOrg: next };
        }),
    }),
    {
      name: "opspilot:investigation-ui",
    },
  ),
);
