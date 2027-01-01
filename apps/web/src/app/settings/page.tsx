"use client";

import { useEffect, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { useT } from "@/lib/i18n-context";
import { useAuthRole } from "@/hooks/use-auth-role";
import { getHealthStatus, type HealthStatus } from "@/lib/api";
import { AppearanceSection } from "./sections/AppearanceSection";
import { NotificationsSection } from "./sections/NotificationsSection";
import { UsageSection } from "./sections/UsageSection";
import { DataExportSection } from "./sections/DataExportSection";
import { TemplatesSection } from "./sections/TemplatesSection";
import { AccountSection } from "./sections/AccountSection";
import { DeviceTokensSection } from "./sections/DeviceTokensSection";
import { SchedulingSettingsSection } from "./sections/SchedulingSettingsSection";
import { PersonalAiSection } from "./sections/PersonalAiSection";

const AdminSettingsPanel = dynamic(
  () =>
    import("./sections/AdminSettingsPanel").then((m) => m.AdminSettingsPanel),
  { ssr: false },
);

export default function SettingsPage() {
  const router = useRouter();
  const t = useT();
  const tRef = useRef(t);
  tRef.current = t;
  const { isAdmin = false, isGuest, roleReady = true, exitGuestMode } = useAuthRole();

  const [initialHealth, setInitialHealth] = useState<HealthStatus | null>(null);
  const [authEnabled, setAuthEnabled] = useState<boolean | undefined>(undefined);
  const healthErrorShown = useRef(false);

  // 非管理员仅做一次轻量健康探测（判断 auth_enabled），30s 定时轮询已下沉至管理员专用的 AdminHealthBlock。
  useEffect(() => {
    if (!roleReady || isGuest) return;
    let cancelled = false;
    void getHealthStatus()
      .then((res) => {
        if (cancelled) return;
        setInitialHealth(res);
        setAuthEnabled(Boolean(res.auth_enabled));
        healthErrorShown.current = false;
      })
      .catch((error) => {
        if (cancelled) return;
        setInitialHealth(null);
        if (!healthErrorShown.current) {
          toast.error(
            error instanceof Error
              ? error.message
              : tRef.current("settings.runtimeUnavailable"),
          );
          healthErrorShown.current = true;
        }
      });
    return () => {
      cancelled = true;
    };
  }, [isGuest, roleReady]);

  if (!roleReady) {
    return (
      <div
        data-testid="settings-loading"
        className="flex min-h-screen items-center justify-center bg-background p-6"
      >
        <p className="text-sm text-muted-foreground">{t("common.loading")}</p>
      </div>
    );
  }

  if (isGuest) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-background p-6">
        <div className="w-full max-w-md rounded-2xl border border-border bg-card p-6 text-center space-y-4">
          <h1 className="text-lg font-semibold text-foreground">{t("guest.settingsRestrictedTitle")}</h1>
          <p className="text-sm text-muted-foreground">{t("guest.settingsRestrictedDesc")}</p>
          <div className="flex items-center justify-center gap-3">
            <button
              type="button"
              onClick={() => router.push("/sets")}
              className="rounded-full bg-brand px-4 py-2 text-sm font-medium text-brand-foreground"
            >
              {t("settings.back")}
            </button>
            <button
              type="button"
              onClick={exitGuestMode}
              className="rounded-full border border-border px-4 py-2 text-sm text-foreground hover:bg-muted"
            >
              {t("guest.exitMode")}
            </button>
          </div>
        </div>
      </div>
    );
  }

  const showDeviceTokensNav = Boolean(authEnabled);

  return (
    <div className="min-h-screen bg-background">
      <header className="sticky top-0 z-30 border-b border-border bg-background/95 backdrop-blur-md px-4 sm:px-6 py-3 flex flex-wrap items-center gap-3">
        <button
          type="button"
          onClick={() => router.push("/")}
          className="text-sm text-muted-foreground hover:text-foreground transition-colors"
          aria-label={t("settings.back")}
        >
          &larr; {t("settings.back")}
        </button>
        <h1 className="text-lg font-bold text-foreground">
          {t("nav.settings")}
        </h1>
        <nav
          aria-label={t("settings.nav.label")}
          className="ml-auto flex flex-wrap items-center gap-1.5 text-xs"
        >
          <a
            href="#settings-personal-ai"
            className="rounded-lg px-2.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
          >
            {t("settings.nav.personalAi")}
          </a>
          {isAdmin ? (
            <a
              href="#settings-ai"
              className="rounded-lg px-2.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
            >
              {t("settings.nav.ai")}
            </a>
          ) : null}
          {isAdmin ? (
            <a
              href="#settings-admin"
              className="rounded-lg px-2.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
            >
              {t("settings.nav.admin")}
            </a>
          ) : null}
          {showDeviceTokensNav ? (
            <a
              href="#settings-devices"
              className="rounded-lg px-2.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
            >
              {t("settings.nav.devices")}
            </a>
          ) : null}
          <a
            href="#settings-preferences"
            className="rounded-lg px-2.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
          >
            {t("settings.nav.preferences")}
          </a>
          <a
            href="#settings-data"
            className="rounded-lg px-2.5 py-1 text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
          >
            {t("settings.nav.dataAccount")}
          </a>
        </nav>
      </header>

      <div className="max-w-4xl mx-auto p-6 md:p-8 space-y-8">
        <div id="settings-personal-ai" className="scroll-mt-20">
          <PersonalAiSection />
        </div>

        {isAdmin ? (
          <AdminSettingsPanel
            initialHealth={initialHealth}
            onAuthEnabledChange={setAuthEnabled}
          />
        ) : null}

        <div id="settings-devices" className="scroll-mt-20">
          <DeviceTokensSection authEnabled={authEnabled} />
        </div>

        <div id="settings-preferences" className="scroll-mt-20 space-y-8">
          <SchedulingSettingsSection />

          <AppearanceSection />

          <NotificationsSection />

          <TemplatesSection />
        </div>

        <div id="settings-data" className="scroll-mt-20 space-y-8">
          <UsageSection />

          <DataExportSection />

          <AccountSection />
        </div>
      </div>
    </div>
  );
}
