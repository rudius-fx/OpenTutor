"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  getPersonalAiConfig,
  testPersonalAiConnection,
  updatePersonalAiConfig,
  type PersonalAiConfig,
} from "@/lib/api";
import { refreshAuthRole } from "@/hooks/use-auth-role";
import { useT, useTF } from "@/lib/i18n-context";

const PERSONAL_PROVIDERS = [
  "deepseek",
  "openai",
  "anthropic",
  "openrouter",
  "gemini",
  "groq",
  "custom",
] as const;

export function PersonalAiSection() {
  const t = useT();
  const tf = useTF();
  const tRef = useRef(t);
  tRef.current = t;

  const [config, setConfig] = useState<PersonalAiConfig | null>(null);
  const [loading, setLoading] = useState(true);
  const [savingLlm, setSavingLlm] = useState(false);
  const [testingLlm, setTestingLlm] = useState(false);
  const [savingMineru, setSavingMineru] = useState(false);

  const [provider, setProvider] = useState<string>("");
  const [model, setModel] = useState<string>("");
  const [baseUrl, setBaseUrl] = useState<string>("");
  const [apiKeyDraft, setApiKeyDraft] = useState<string>("");

  const [mineruTokenDraft, setMineruTokenDraft] = useState<string>("");
  const [mineruVersion, setMineruVersion] = useState<"vlm" | "pipeline">("vlm");
  const [testResult, setTestResult] = useState<string | null>(null);

  const applyConfig = useCallback((next: PersonalAiConfig) => {
    setConfig(next);
    setProvider(next.provider ?? "");
    setModel(next.model ?? "");
    setBaseUrl(next.base_url ?? "");
    setApiKeyDraft("");
    setMineruTokenDraft("");
    setMineruVersion(next.mineru_model_version === "pipeline" ? "pipeline" : "vlm");
  }, []);

  const loadConfig = useCallback(async () => {
    setLoading(true);
    try {
      const data = await getPersonalAiConfig();
      applyConfig(data);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : tRef.current("personalAi.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [applyConfig]);

  useEffect(() => {
    void loadConfig();
  }, [loadConfig]);

  const selectedProviderMeta = config?.providers.find((item) => item.provider === provider) ?? null;

  const handleSaveLlm = useCallback(
    async (e: React.FormEvent) => {
      e.preventDefault();
      if (savingLlm) return;
      setSavingLlm(true);
      setTestResult(null);
      try {
        const payload: Parameters<typeof updatePersonalAiConfig>[0] = {
          provider: provider || null,
          model: model.trim() || null,
        };
        if (provider === "custom") {
          payload.base_url = baseUrl.trim() || null;
        }
        const trimmedKey = apiKeyDraft.trim();
        if (provider && trimmedKey) {
          payload.provider_keys = { [provider]: trimmedKey };
        }
        const updated = await updatePersonalAiConfig(payload);
        applyConfig(updated);
        await refreshAuthRole();
        toast.success(t("personalAi.savedToast"));
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("personalAi.saveFailed"));
      } finally {
        setSavingLlm(false);
      }
    },
    [apiKeyDraft, applyConfig, baseUrl, model, provider, savingLlm, t],
  );

  const handleClearProviderKey = useCallback(async () => {
    if (!provider || savingLlm) return;
    setSavingLlm(true);
    setTestResult(null);
    try {
      const updated = await updatePersonalAiConfig({
        provider_keys: { [provider]: "" },
      });
      applyConfig(updated);
      await refreshAuthRole();
      toast.success(t("personalAi.keyClearedToast"));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("personalAi.saveFailed"));
    } finally {
      setSavingLlm(false);
    }
  }, [applyConfig, provider, savingLlm, t]);

  const handleTestConnection = useCallback(async () => {
    if (!provider || testingLlm) return;
    setTestingLlm(true);
    setTestResult(null);
    try {
      const res = await testPersonalAiConnection({
        provider,
        model: model.trim() || undefined,
        api_key: apiKeyDraft.trim() || undefined,
        base_url: provider === "custom" ? baseUrl.trim() || undefined : undefined,
      });
      if (res.ok) {
        const msg = tf("personalAi.testSuccess", {
          provider: res.provider,
          model: res.model,
        });
        setTestResult(msg);
        toast.success(msg);
      } else {
        setTestResult(t("personalAi.testUnexpected"));
        toast.error(t("personalAi.testUnexpected"));
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : t("personalAi.testFailed");
      setTestResult(msg);
      toast.error(msg);
    } finally {
      setTestingLlm(false);
    }
  }, [apiKeyDraft, baseUrl, model, provider, t, testingLlm, tf]);

  const handleSaveMineru = useCallback(
    async (e: React.FormEvent) => {
      e.preventDefault();
      if (savingMineru) return;
      setSavingMineru(true);
      try {
        const payload: Parameters<typeof updatePersonalAiConfig>[0] = {
          mineru_model_version: mineruVersion,
        };
        const trimmed = mineruTokenDraft.trim();
        if (trimmed) {
          payload.mineru_api_token = trimmed;
        }
        const updated = await updatePersonalAiConfig(payload);
        applyConfig(updated);
        await refreshAuthRole();
        toast.success(t("personalAi.mineruSavedToast"));
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("personalAi.saveFailed"));
      } finally {
        setSavingMineru(false);
      }
    },
    [applyConfig, mineruTokenDraft, mineruVersion, savingMineru, t],
  );

  const handleClearMineruToken = useCallback(async () => {
    if (savingMineru) return;
    setSavingMineru(true);
    try {
      const updated = await updatePersonalAiConfig({ mineru_api_token: "" });
      applyConfig(updated);
      await refreshAuthRole();
      toast.success(t("personalAi.mineruClearedToast"));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("personalAi.saveFailed"));
    } finally {
      setSavingMineru(false);
    }
  }, [applyConfig, savingMineru, t]);

  const sourceBanner = (() => {
    if (!config) return null;
    if (config.effective_source === "personal") {
      return {
        tone: "border-emerald-500/40 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300",
        label: t("personalAi.sourcePersonal"),
      };
    }
    if (config.effective_source === "shared") {
      return {
        tone: "border-brand/40 bg-brand/10 text-brand",
        label: t("personalAi.sourceShared"),
      };
    }
    return {
      tone: "border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-300",
      label: t("personalAi.sourceNone"),
    };
  })();

  return (
    <section data-testid="settings-personal-ai" className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="font-medium text-foreground">{t("personalAi.title")}</h2>
          <p className="text-sm text-muted-foreground">{t("personalAi.description")}</p>
        </div>
        {sourceBanner && (
          <span className={`rounded-full border px-3 py-1 text-xs font-medium ${sourceBanner.tone}`}>
            {sourceBanner.label}
          </span>
        )}
      </div>

      {config && !config.encryption_configured && (
        <div
          role="alert"
          className="rounded-xl border border-amber-400/60 bg-amber-50/80 px-4 py-3 text-xs text-amber-950 dark:bg-amber-950/30 dark:text-amber-200"
        >
          {t("personalAi.encryptionMissingWarning")}
        </div>
      )}

      {loading && !config ? (
        <div className="rounded-xl border border-border bg-card p-4 text-xs text-muted-foreground">
          {t("common.loading")}
        </div>
      ) : (
        <div className="space-y-4">
          <form
            onSubmit={(e) => void handleSaveLlm(e)}
            className="space-y-4 rounded-xl border border-border bg-card p-4"
          >
            <div>
              <h3 className="text-sm font-medium text-foreground">{t("personalAi.llmTitle")}</h3>
              <p className="text-xs text-muted-foreground">{t("personalAi.llmDescription")}</p>
            </div>

            <div className="grid gap-3 md:grid-cols-2">
              <label className="space-y-1 text-xs">
                <span className="font-medium text-foreground">{t("personalAi.providerLabel")}</span>
                <select
                  aria-label={t("personalAi.providerLabel")}
                  value={provider}
                  onChange={(e) => {
                    const nextProv = e.target.value;
                    setProvider(nextProv);
                    setApiKeyDraft("");
                    setTestResult(null);
                  }}
                  className="h-9 w-full rounded-md border border-border bg-background px-2.5 text-xs text-foreground outline-none focus:border-brand"
                >
                  <option value="">{t("personalAi.followSharedOption")}</option>
                  {PERSONAL_PROVIDERS.map((p) => {
                    const st = config?.providers.find((x) => x.provider === p);
                    return (
                      <option key={p} value={p}>
                        {p}
                        {st?.has_key ? ` (${t("personalAi.keySavedShort")})` : ""}
                      </option>
                    );
                  })}
                </select>
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-medium text-foreground">{t("personalAi.modelLabel")}</span>
                <input
                  type="text"
                  value={model}
                  onChange={(e) => setModel(e.target.value)}
                  disabled={!provider}
                  placeholder={selectedProviderMeta?.default_model ?? t("personalAi.modelPlaceholder")}
                  className="h-9 w-full rounded-md border border-border bg-background px-2.5 text-xs text-foreground outline-none focus:border-brand disabled:opacity-50"
                />
              </label>
            </div>

            {provider === "custom" && (
              <label className="block space-y-1 text-xs">
                <span className="font-medium text-foreground">{t("personalAi.baseUrlLabel")}</span>
                <input
                  type="url"
                  required
                  value={baseUrl}
                  onChange={(e) => setBaseUrl(e.target.value)}
                  placeholder="https://api.example.com/v1"
                  className="h-9 w-full rounded-md border border-border bg-background px-2.5 text-xs text-foreground outline-none focus:border-brand"
                />
                <span className="block text-[11px] text-muted-foreground">
                  {t("personalAi.baseUrlHint")}
                </span>
              </label>
            )}

            {provider && (
              <label className="block space-y-1 text-xs">
                <span className="font-medium text-foreground">{t("personalAi.apiKeyLabel")}</span>
                <input
                  type="password"
                  autoComplete="new-password"
                  value={apiKeyDraft}
                  onChange={(e) => setApiKeyDraft(e.target.value)}
                  placeholder={
                    selectedProviderMeta?.has_key
                      ? t("personalAi.apiKeySavedPlaceholder")
                      : t("personalAi.apiKeyPlaceholder")
                  }
                  className="h-9 w-full rounded-md border border-border bg-background px-2.5 text-xs text-foreground outline-none focus:border-brand"
                />
              </label>
            )}

            {testResult && (
              <p className="text-xs text-muted-foreground" role="status">
                {testResult}
              </p>
            )}

            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="submit"
                size="sm"
                disabled={savingLlm || (Boolean(apiKeyDraft.trim()) && !config?.encryption_configured)}
              >
                {savingLlm ? t("common.saving") : t("personalAi.saveLlm")}
              </Button>
              {provider && (
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={testingLlm || (!apiKeyDraft.trim() && !selectedProviderMeta?.has_key)}
                  onClick={() => void handleTestConnection()}
                >
                  {testingLlm ? t("personalAi.testing") : t("personalAi.testConnection")}
                </Button>
              )}
              {provider && selectedProviderMeta?.has_key && (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  disabled={savingLlm}
                  onClick={() => void handleClearProviderKey()}
                >
                  {t("personalAi.clearKey")}
                </Button>
              )}
            </div>
          </form>

          <form
            onSubmit={(e) => void handleSaveMineru(e)}
            className="space-y-4 rounded-xl border border-border bg-card p-4"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div>
                <h3 className="text-sm font-medium text-foreground">{t("personalAi.mineruTitle")}</h3>
                <p className="text-xs text-muted-foreground">{t("personalAi.mineruDescription")}</p>
              </div>
              <span className="rounded-full bg-muted px-2.5 py-0.5 text-[11px] text-muted-foreground">
                {config?.effective_mineru_source === "personal"
                  ? t("personalAi.mineruSourcePersonal")
                  : config?.effective_mineru_source === "shared"
                    ? t("personalAi.mineruSourceShared")
                    : t("personalAi.mineruSourceNone")}
              </span>
            </div>

            <div className="grid gap-3 md:grid-cols-2">
              <label className="space-y-1 text-xs">
                <span className="font-medium text-foreground">{t("personalAi.mineruTokenLabel")}</span>
                <input
                  type="password"
                  autoComplete="new-password"
                  value={mineruTokenDraft}
                  onChange={(e) => setMineruTokenDraft(e.target.value)}
                  placeholder={
                    config?.mineru_configured
                      ? t("personalAi.apiKeySavedPlaceholder")
                      : t("personalAi.mineruTokenPlaceholder")
                  }
                  className="h-9 w-full rounded-md border border-border bg-background px-2.5 text-xs text-foreground outline-none focus:border-brand"
                />
              </label>

              <label className="space-y-1 text-xs">
                <span className="font-medium text-foreground">{t("personalAi.mineruVersionLabel")}</span>
                <select
                  aria-label={t("personalAi.mineruVersionLabel")}
                  value={mineruVersion}
                  onChange={(e) =>
                    setMineruVersion(e.target.value === "pipeline" ? "pipeline" : "vlm")
                  }
                  className="h-9 w-full rounded-md border border-border bg-background px-2.5 text-xs text-foreground outline-none focus:border-brand"
                >
                  <option value="vlm">vlm</option>
                  <option value="pipeline">pipeline</option>
                </select>
              </label>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <Button
                type="submit"
                size="sm"
                disabled={savingMineru || (Boolean(mineruTokenDraft.trim()) && !config?.encryption_configured)}
              >
                {savingMineru ? t("common.saving") : t("personalAi.saveMineru")}
              </Button>
              {config?.mineru_configured && (
                <Button
                  type="button"
                  size="sm"
                  variant="ghost"
                  disabled={savingMineru}
                  onClick={() => void handleClearMineruToken()}
                >
                  {t("personalAi.clearMineru")}
                </Button>
              )}
            </div>
          </form>
        </div>
      )}
    </section>
  );
}
