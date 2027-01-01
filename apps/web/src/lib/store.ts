"use client";

import type { Organization, User } from "@vlsi-studio/shared-types";
import { create } from "zustand";

interface StudioState {
  user: User | null;
  organizations: Organization[];
  activeOrgId: string | null;
  wsConnected: boolean;
  setUser: (user: User | null) => void;
  setOrganizations: (orgs: Organization[]) => void;
  setActiveOrgId: (orgId: string | null) => void;
  setWsConnected: (connected: boolean) => void;
  reset: () => void;
}

export const useStudioStore = create<StudioState>((set) => ({
  user: null,
  organizations: [],
  activeOrgId: null,
  wsConnected: false,
  setUser: (user) => set({ user }),
  setOrganizations: (organizations) =>
    set((state) => ({
      organizations,
      activeOrgId:
        state.activeOrgId && organizations.some((o) => o.id === state.activeOrgId)
          ? state.activeOrgId
          : (organizations[0]?.id ?? null),
    })),
  setActiveOrgId: (activeOrgId) => set({ activeOrgId }),
  setWsConnected: (wsConnected) => set({ wsConnected }),
  reset: () =>
    set({
      user: null,
      organizations: [],
      activeOrgId: null,
      wsConnected: false,
    }),
}));
