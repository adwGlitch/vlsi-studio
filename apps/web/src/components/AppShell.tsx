"use client";

import * as React from "react";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import {
  Activity,
  BarChart3,
  Cpu,
  FileCode2,
  FolderKanban,
  GitBranch,
  Grid3x3,
  Layers,
  LayoutDashboard,
  LogOut,
  Menu,
  Radio,
  Settings,
  ShieldCheck,
  Sparkles,
  X,
} from "lucide-react";
import { Badge, Button, LoadingState, cn } from "@vlsi-studio/ui";
import { apiClient } from "@/lib/api";
import { STUDIO_NAV_ITEMS, type StudioNavItem } from "@/lib/modules";
import { useStudioStore } from "@/lib/store";

const ICONS: Record<StudioNavItem["icon"], React.ComponentType<{ className?: string }>> = {
  "layout-dashboard": LayoutDashboard,
  "folder-kanban": FolderKanban,
  "file-code-2": FileCode2,
  "git-branch": GitBranch,
  activity: Activity,
  "shield-check": ShieldCheck,
  cpu: Cpu,
  "grid-3x3": Grid3x3,
  layers: Layers,
  "bar-chart-3": BarChart3,
  sparkles: Sparkles,
  settings: Settings,
};

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const router = useRouter();
  const {
    user,
    organizations,
    activeOrgId,
    wsConnected,
    setUser,
    setOrganizations,
    setActiveOrgId,
    setWsConnected,
    reset,
  } = useStudioStore();
  const [bootstrapping, setBootstrapping] = React.useState(true);
  const [drawerOpen, setDrawerOpen] = React.useState(false);

  React.useEffect(() => {
    let mounted = true;
    async function bootstrap() {
      try {
        const [me, orgPage] = await Promise.all([
          apiClient.me(),
          apiClient.listOrganizations(1, 50),
        ]);
        if (!mounted) return;
        setUser(me);
        setOrganizations(orgPage.items);
      } catch {
        if (!mounted) return;
        reset();
        router.replace("/login");
      } finally {
        if (mounted) setBootstrapping(false);
      }
    }
    bootstrap();
    return () => {
      mounted = false;
    };
  }, [router, setUser, setOrganizations, reset]);

  React.useEffect(() => {
    if (!user) return;
    const disconnect = apiClient.connectDashboardStream(
      () => {
        // Pages subscribe or refresh via window custom event
        window.dispatchEvent(new CustomEvent("vlsi:ws-event"));
      },
      (state) => {
        setWsConnected(state === "open");
      },
    );
    return disconnect;
  }, [user, setWsConnected]);

  const handleLogout = async () => {
    try {
      await apiClient.logout();
    } finally {
      reset();
      router.replace("/login");
    }
  };

  if (bootstrapping) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-[#090b10]">
        <LoadingState label="Restoring secure engineering session..." />
      </div>
    );
  }

  if (!user) {
    return null;
  }

  const activeItems = STUDIO_NAV_ITEMS.filter((i) => i.status === "active");
  const plannedItems = STUDIO_NAV_ITEMS.filter((i) => i.status === "planned");

  const renderNav = (items: StudioNavItem[]) =>
    items.map((item) => {
      const Icon = ICONS[item.icon];
      const active =
        item.href === "/"
          ? pathname === "/"
          : pathname === item.href || pathname.startsWith(`${item.href}/`);
      return (
        <Link
          key={item.slug}
          href={item.href}
          onClick={() => setDrawerOpen(false)}
          className={cn(
            "flex items-center justify-between gap-2 rounded-[4px] px-2.5 py-1.5 text-xs transition-colors",
            active
              ? "bg-[#172554]/60 text-[#93c5fd] border border-[#1d4ed8]/60"
              : "text-[#94a3b8] border border-transparent hover:bg-[#141923] hover:text-[#e2e8f0]",
          )}
        >
          <span className="flex items-center gap-2 min-w-0">
            <Icon className="h-3.5 w-3.5 shrink-0" />
            <span className="truncate">{item.label}</span>
          </span>
          {item.status === "planned" ? (
            <span className="font-mono text-[9px] uppercase tracking-wider text-[#94a3b8]">
              {item.milestone}
            </span>
          ) : null}
        </Link>
      );
    });

  const sidebarContent = (
    <div className="flex h-full flex-col bg-[#0c0f15] border-r border-[#1e2430]">
      <div className="flex h-12 items-center justify-between border-b border-[#1e2430] px-3.5">
        <Link href="/" className="flex items-center gap-2">
          <div className="flex h-6 w-6 items-center justify-center rounded-[3px] border border-[#3b82f6]/50 bg-[#172554]/60 font-mono text-[11px] font-bold text-[#93c5fd]">
            VS
          </div>
          <div className="leading-none">
            <div className="text-xs font-semibold tracking-wide text-[#f1f5f9]">VLSI Studio</div>
            <div className="font-mono text-[9px] text-[#64748b]">v0.1.0-m1</div>
          </div>
        </Link>
        <button
          type="button"
          className="rounded p-1 text-[#64748b] hover:text-[#e2e8f0] lg:hidden cursor-pointer"
          onClick={() => setDrawerOpen(false)}
          aria-label="Close navigation"
        >
          <X className="h-4 w-4" />
        </button>
      </div>

      <nav className="flex-1 overflow-y-auto px-2 py-3 space-y-4">
        <div>
          <div className="px-2.5 pb-1.5 font-mono text-[10px] uppercase tracking-wider text-[#94a3b8]">
            Platform (M1 Active)
          </div>
          <div className="space-y-0.5">{renderNav(activeItems)}</div>
        </div>
        <div>
          <div className="px-2.5 pb-1.5 font-mono text-[10px] uppercase tracking-wider text-[#94a3b8]">
            EDA Workbenches (Planned)
          </div>
          <div className="space-y-0.5">{renderNav(plannedItems)}</div>
        </div>
      </nav>

      <div className="border-t border-[#1e2430] p-3">
        <div className="flex items-center justify-between gap-2">
          <div className="min-w-0">
            <div className="truncate text-xs font-medium text-[#e2e8f0]">{user.full_name}</div>
            <div className="truncate font-mono text-[10px] text-[#94a3b8]" title={user.email}>
              {user.email}
            </div>
          </div>
          <Button
            variant="ghost"
            size="sm"
            onClick={handleLogout}
            title="Sign out"
            aria-label="Sign out"
          >
            <LogOut className="h-3.5 w-3.5" />
          </Button>
        </div>
      </div>
    </div>
  );

  return (
    <div className="flex min-h-screen bg-[#090b10] text-[#f1f5f9]">
      {/* Desktop sidebar */}
      <aside className="hidden w-60 shrink-0 lg:sticky lg:top-0 lg:block lg:h-screen">
        {sidebarContent}
      </aside>

      {/* Mobile drawer */}
      {drawerOpen ? (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div className="w-60 shrink-0">{sidebarContent}</div>
          <button
            type="button"
            aria-label="Dismiss navigation overlay"
            className="flex-1 bg-black/70"
            onClick={() => setDrawerOpen(false)}
          />
        </div>
      ) : null}

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-12 shrink-0 items-center justify-between gap-3 border-b border-[#1e2430] bg-[#0c0f15] px-4">
          <div className="flex items-center gap-3 min-w-0">
            <button
              type="button"
              onClick={() => setDrawerOpen(true)}
              aria-label="Open navigation"
              className="rounded p-1 text-[#94a3b8] hover:bg-[#141923] hover:text-[#f1f5f9] lg:hidden cursor-pointer"
            >
              <Menu className="h-4 w-4" />
            </button>
            <select
              aria-label="Active workspace"
              value={activeOrgId ?? ""}
              onChange={(e) => setActiveOrgId(e.target.value)}
              className="h-7 max-w-[170px] min-w-0 truncate rounded-[4px] border border-[#252d3c] bg-[#090b10] px-2 text-xs text-[#e2e8f0] focus:border-[#3b82f6] focus:outline-none sm:max-w-xs"
            >
              {organizations.map((org) => (
                <option key={org.id} value={org.id}>
                  {org.name}
                </option>
              ))}
            </select>
            <Badge tone="neutral" className="hidden sm:inline-flex">
              M1 Foundation
            </Badge>
          </div>
          <div className="flex items-center gap-3">
            <div className="flex items-center gap-1.5 font-mono text-[10px] uppercase tracking-wider text-[#94a3b8]">
              <Radio className={cn("h-3 w-3", wsConnected ? "text-[#4ade80]" : "text-[#64748b]")} />
              <span className="hidden sm:inline">
                {wsConnected ? "Live Stream" : "Stream Idle"}
              </span>
            </div>
          </div>
        </header>

        <main className="flex-1 overflow-y-auto p-4 lg:p-6">{children}</main>
      </div>
    </div>
  );
}
