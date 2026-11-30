import { create } from "zustand";
import { persist } from "zustand/middleware";

interface WorkspaceState {
  activeOrganizationId: string | null;
  setActiveOrganizationId: (organizationId: string | null) => void;
  clearActiveOrganization: () => void;
}

/**
 * Stores only the user's selected organization UI preference.
 * Never treated as authorization proof; every API call is verified server-side.
 */
export const useWorkspaceStore = create<WorkspaceState>()(
  persist(
    (set) => ({
      activeOrganizationId: null,
      setActiveOrganizationId: (organizationId) => set({ activeOrganizationId: organizationId }),
      clearActiveOrganization: () => set({ activeOrganizationId: null }),
    }),
    {
      name: "opspilot:workspace-ui",
    },
  ),
);
