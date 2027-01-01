"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { useT } from "@/lib/i18n-context";
import {
  getHealthStatus,
  getLlmRuntimeConfig,
  type HealthStatus,
  type LlmRuntimeConfig,
} from "@/lib/api";
import { RuntimeAlert } from "@/components/shared/runtime-alert";
import type { ProviderName } from "./types";
import { RuntimeStatusSection } from "./RuntimeStatusSection";
import { ProviderConnectionsSection } from "./ProviderConnectionsSection";
import { MinerUSection } from "./MinerUSection";
import { OllamaSection } from "./OllamaSection";
import { RegistrationAdminSection } from "./RegistrationAdminSection";
import { UserManagementSection } from "./UserManagementSection";
import { AdminUsageSection } from "./AdminUsageSection";

interface AdminHealthBlockProps {
  initialHealth: HealthStatus | null;
  refreshSignal: number;
  onAuthEnabledChange?: (authEnabled: boolean) => void;
}

/** 独立健康轮询子组件：30s 轮询仅重渲染状态卡片，避免触发整个设置页重渲染。 */
function AdminHealthBlock({
  initialHealth,
  refreshSignal,
  onAuthEnabledChange,
}: AdminHealthBlockProps) {
  const t = useT();
  const tRef = useRef(t);
  tRef.current = t;
  const onAuthEnabledChangeRef = useRef(onAuthEnabledChange);
  onAuthEnabledChangeRef.current = onAuthEnabledChange;

  const [health, setHealth] = useState<HealthStatus | null>(initialHealth);
  const [healthLoading, setHealthLoading] = useState(initialHealth === null);
  const healthErrorShown = useRef(false);
  const initializedFromProp = useRef(false);

  useEffect(() => {
    if (initialHealth && !initializedFromProp.current) {
      initializedFromProp.current = true;
      setHealth(initialHealth);
      setHealthLoading(false);
    }
  }, [initialHealth]);

  const loadHealth = useCallback(async () => {
    setHealthLoading(true);
    try {
      const next = await getHealthStatus();
      setHealth(next);
      onAuthEnabledChangeRef.current?.(Boolean(next.auth_enabled));
      healthErrorShown.current = false;
    } catch (error) {
      setHealth(null);
      if (!healthErrorShown.current) {
        toast.error(
          error instanceof Error
            ? error.message
            : tRef.current("settings.runtimeUnavailable"),
        );
        healthErrorShown.current = true;
      }
    } finally {
      setHealthLoading(false);
    }
  }, []);

  useEffect(() => {
    const id = setInterval(() => {
      void loadHealth();
    }, 30_000);
    return () => clearInterval(id);
  }, [loadHealth]);

  useEffect(() => {
    if (refreshSignal > 0) {
      void loadHealth();
    }
  }, [refreshSignal, loadHealth]);

  return (
    <>
      <RuntimeAlert health={health} />
      <RuntimeStatusSection
        health={health}
        healthLoading={healthLoading}
        onRefresh={() => void loadHealth()}
      />
    </>
  );
}

interface AdminSettingsPanelProps {
  initialHealth: HealthStatus | null;
  onAuthEnabledChange?: (authEnabled: boolean) => void;
}

export function AdminSettingsPanel({
  initialHealth,
  onAuthEnabledChange,
}: AdminSettingsPanelProps) {
  const t = useT();
  const tRef = useRef(t);
  tRef.current = t;

  const [runtimeConfig, setRuntimeConfig] = useState<LlmRuntimeConfig | null>(null);
  const [runtimeLoading, setRuntimeLoading] = useState(false);
  const [savingRuntime, setSavingRuntime] = useState(false);
  const [provider, setProvider] = useState<ProviderName>("ollama");
  const [model, setModel] = useState("llama3.2:3b");
  const [llmRequired, setLlmRequired] = useState(false);
  const [showAllProviders, setShowAllProviders] = useState(false);
  const [healthRefreshSignal, setHealthRefreshSignal] = useState(0);
  const runtimeErrorShown = useRef(false);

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
        toast.error(
          error instanceof Error
            ? error.message
            : tRef.current("settings.runtimeUnavailable"),
        );
        runtimeErrorShown.current = true;
      }
    } finally {
      setRuntimeLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadRuntimeConfig();
  }, [loadRuntimeConfig]);

  const triggerHealthRefresh = useCallback(() => {
    setHealthRefreshSignal((n) => n + 1);
  }, []);

  const showOllamaSection = provider === "ollama" || showAllProviders;

  return (
    <>
      <div id="settings-ai" className="scroll-mt-20 space-y-8">
        <AdminHealthBlock
          initialHealth={initialHealth}
          refreshSignal={healthRefreshSignal}
          onAuthEnabledChange={onAuthEnabledChange}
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
          onRuntimeSaved={setRuntimeConfig}
          onRefreshConfig={() => void loadRuntimeConfig()}
          onRefreshHealth={triggerHealthRefresh}
          setSavingRuntime={setSavingRuntime}
        />

        <MinerUSection
          runtimeConfig={runtimeConfig}
          onRuntimeSaved={setRuntimeConfig}
        />

        {showOllamaSection ? (
          <OllamaSection
            provider={provider}
            model={model}
            savingRuntime={savingRuntime}
            onProviderChange={setProvider}
            onModelChange={setModel}
            onRuntimeSaved={setRuntimeConfig}
            onRefreshHealth={triggerHealthRefresh}
            setSavingRuntime={setSavingRuntime}
          />
        ) : null}
      </div>

      <div id="settings-admin" className="scroll-mt-20 space-y-8">
        <RegistrationAdminSection />
        <UserManagementSection />
        <AdminUsageSection />
      </div>
    </>
  );
}
