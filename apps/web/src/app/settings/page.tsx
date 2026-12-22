"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { toast } from "sonner";
import { useT } from "@/lib/i18n-context";
import { useAuthRole } from "@/hooks/use-auth-role";
import {
  getHealthStatus,
  getLlmRuntimeConfig,
  type HealthStatus,
  type LlmRuntimeConfig,
} from "@/lib/api";
import type { ProviderName } from "./sections/types";
import {
  RuntimeStatusSection,
  ProviderConnectionsSection,
  MinerUSection,
  OllamaSection,
  AppearanceSection,
  NotificationsSection,
  UsageSection,
  DataExportSection,
  TemplatesSection,
  AccountSection,
  DeviceTokensSection,
  SchedulingSettingsSection,
  RegistrationAdminSection,
  UserManagementSection,
  PersonalAiSection,
  AdminUsageSection,
} from "./sections";
import { RuntimeAlert } from "@/components/shared/runtime-alert";

export default function SettingsPage() {
  const router = useRouter();
  const t = useT();
  const { isAdmin = false, isGuest, roleReady = true, exitGuestMode } = useAuthRole();

  const [health, setHealth] = useState<HealthStatus | null>(null);
  const [healthLoading, setHealthLoading] = useState(true);
  const [runtimeConfig, setRuntimeConfig] = useState<LlmRuntimeConfig | null>(null);
  const [runtimeLoading, setRuntimeLoading] = useState(false);
  const [savingRuntime, setSavingRuntime] = useState(false);
  const [provider, setProvider] = useState<ProviderName>("ollama");
  const [model, setModel] = useState("llama3.2:3b");
  const [llmRequired, setLlmRequired] = useState(false);
  const [showAllProviders, setShowAllProviders] = useState(false);
  const healthErrorShown = useRef(false);
  const runtimeErrorShown = useRef(false);

  const loadHealth = useCallback(async () => {
    setHealthLoading(true);
    try {
      setHealth(await getHealthStatus());
      healthErrorShown.current = false;
    } catch (error) {
      setHealth(null);
      if (!healthErrorShown.current) {
        toast.error(error instanceof Error ? error.message : t("settings.runtimeUnavailable"));
        healthErrorShown.current = true;
      }
    } finally {
      setHealthLoading(false);
    }
  }, [t]);

  const loadRuntimeConfig = useCallback(async () => {
    setRuntimeLoading(true);
    try {
      const config = await getLlmRuntimeConfig();
      setRuntimeConfig(config);
      setProvider((config.provider as ProviderName) || "ollama");
      setModel(config.model || "llama3.2:3b");
      setLlmRequired(config.llm_required);
      runtimeErrorShown.current = false;
    } catch (error) {
      setRuntimeConfig(null);
      if (!runtimeErrorShown.current) {
        toast.error(error instanceof Error ? error.message : t("settings.runtimeUnavailable"));
        runtimeErrorShown.current = true;
      }
    } finally {
      setRuntimeLoading(false);
    }
  }, [t]);

  useEffect(() => {
    if (!roleReady || isGuest) return;
    void loadHealth();
    const id = setInterval(() => void loadHealth(), 30_000);
    return () => clearInterval(id);
  }, [isGuest, roleReady, loadHealth]);

  useEffect(() => {
    if (!roleReady || isGuest || !isAdmin) return;
    void loadRuntimeConfig();
  }, [isAdmin, isGuest, roleReady, loadRuntimeConfig]);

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

  function handleRuntimeSaved(config: LlmRuntimeConfig): void {
    setRuntimeConfig(config);
  }

  const showDeviceTokensNav = Boolean(health?.auth_enabled);
  const showOllamaSection = provider === "ollama" || showAllProviders;

  return (
    <div className="min-h-screen bg-background">
      <header className="border-b border-border/60 px-6 py-3 flex flex-wrap items-center gap-3 glass sticky top-0 z-10">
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
        {isAdmin ? <RuntimeAlert health={health} /> : null}

        <div id="settings-personal-ai" className="scroll-mt-20">
          <PersonalAiSection />
        </div>

        {isAdmin ? (
          <div id="settings-ai" className="scroll-mt-20 space-y-8">
            <RuntimeStatusSection
              health={health}
              healthLoading={healthLoading}
              onRefresh={() => void loadHealth()}
            />

            <ProviderConnectionsSection
              runtimeConfig={runtimeConfig}
              runtimeLoading={runtimeLoading}
              provider={provider}
              model={model}
              llmRequired={llmRequired}
              savingRuntime={savingRuntime}
              showAllProviders={showAllProviders}
              onToggleShowAllProviders={() => setShowAllProviders((v) => !v)}
              onProviderChange={setProvider}
              onModelChange={setModel}
              onLlmRequiredToggle={() => setLlmRequired((value) => !value)}
              onRuntimeSaved={handleRuntimeSaved}
              onRefreshConfig={() => void loadRuntimeConfig()}
              onRefreshHealth={() => void loadHealth()}
              setSavingRuntime={setSavingRuntime}
            />

            <MinerUSection
              runtimeConfig={runtimeConfig}
              onRuntimeSaved={handleRuntimeSaved}
            />

            {showOllamaSection ? (
              <OllamaSection
                provider={provider}
                model={model}
                savingRuntime={savingRuntime}
                onProviderChange={setProvider}
                onModelChange={setModel}
                onRuntimeSaved={handleRuntimeSaved}
                onRefreshHealth={() => void loadHealth()}
                setSavingRuntime={setSavingRuntime}
              />
            ) : null}
          </div>
        ) : null}

        {isAdmin ? (
          <div id="settings-admin" className="scroll-mt-20 space-y-8">
            <RegistrationAdminSection />
            <UserManagementSection />
            <AdminUsageSection />
          </div>
        ) : null}

        <div id="settings-devices" className="scroll-mt-20">
          <DeviceTokensSection authEnabled={health?.auth_enabled} />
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
