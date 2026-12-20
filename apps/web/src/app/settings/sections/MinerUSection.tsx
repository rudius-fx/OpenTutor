"use client";

import { useState } from "react";
import { ExternalLink, FileScan, Loader2, Trash2 } from "lucide-react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { updateLlmRuntimeConfig, type LlmRuntimeConfig } from "@/lib/api";
import { useT } from "@/lib/i18n-context";

interface MinerUSectionProps {
  runtimeConfig: LlmRuntimeConfig | null;
  onRuntimeSaved: (updated: LlmRuntimeConfig) => void;
}

export function MinerUSection({ runtimeConfig, onRuntimeSaved }: MinerUSectionProps) {
  const t = useT();
  const [tokenInput, setTokenInput] = useState("");
  const [draftVersion, setDraftVersion] = useState<"vlm" | "pipeline" | null>(null);
  const [saving, setSaving] = useState(false);

  const configured = Boolean(runtimeConfig?.mineru_configured);
  const currentVersion: "vlm" | "pipeline" =
    runtimeConfig?.mineru_model_version === "pipeline" ? "pipeline" : "vlm";
  const modelVersion = draftVersion ?? currentVersion;

  const handleSave = async () => {
    setSaving(true);
    try {
      const payload: { mineru_api_token?: string; mineru_model_version?: "vlm" | "pipeline" } = {
        mineru_model_version: modelVersion,
      };
      const trimmed = tokenInput.trim();
      if (trimmed) {
        payload.mineru_api_token = trimmed;
      }
      const updated = await updateLlmRuntimeConfig(payload);
      onRuntimeSaved(updated);
      setTokenInput("");
      setDraftVersion(null);
      toast.success(t("settings.mineru.savedToast"));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("settings.mineru.saveFailed"));
    } finally {
      setSaving(false);
    }
  };

  const handleClear = async () => {
    setSaving(true);
    try {
      const updated = await updateLlmRuntimeConfig({ mineru_api_token: "" });
      onRuntimeSaved(updated);
      setTokenInput("");
      toast.success(t("settings.mineru.clearedToast"));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("settings.mineru.saveFailed"));
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="rounded-2xl border border-border bg-card p-6 card-shadow space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="space-y-1">
          <h2 className="text-base font-semibold text-foreground flex items-center gap-2">
            <FileScan className="size-4 text-brand" />
            {t("settings.mineru.title")}
            <Badge
              variant="outline"
              className={
                configured
                  ? "text-[11px] border-emerald-500/40 text-emerald-700 dark:text-emerald-300"
                  : "text-[11px] text-muted-foreground"
              }
            >
              {configured ? t("settings.mineru.configured") : t("settings.mineru.notConfigured")}
            </Badge>
          </h2>
          <p className="text-xs text-muted-foreground">{t("settings.mineru.description")}</p>
        </div>
        <a
          href="https://mineru.net/apiManage"
          target="_blank"
          rel="noopener noreferrer"
          className="inline-flex items-center gap-1 text-xs text-brand hover:underline"
        >
          {t("settings.mineru.getTokenLink")}
          <ExternalLink className="size-3" />
        </a>
      </div>

      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <label className="sm:col-span-2 space-y-1">
          <span className="text-xs font-medium text-muted-foreground">
            {t("settings.mineru.tokenLabel")}
          </span>
          <input
            type="password"
            value={tokenInput}
            disabled={saving}
            onChange={(e) => setTokenInput(e.target.value)}
            placeholder={
              configured
                ? t("settings.mineru.tokenPlaceholderConfigured")
                : t("settings.mineru.tokenPlaceholderEmpty")
            }
            className="w-full rounded-lg border border-border bg-background px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-ring"
            data-testid="mineru-token-input"
          />
        </label>

        <label className="space-y-1">
          <span className="text-xs font-medium text-muted-foreground">
            {t("settings.mineru.modelVersionLabel")}
          </span>
          <select
            value={modelVersion}
            disabled={saving}
            onChange={(e) => setDraftVersion(e.target.value as "vlm" | "pipeline")}
            className="w-full rounded-lg border border-border bg-background px-3 py-2 text-xs focus:outline-none focus:ring-2 focus:ring-ring"
          >
            <option value="vlm">vlm ({t("settings.mineru.modelVlmHint")})</option>
            <option value="pipeline">pipeline ({t("settings.mineru.modelPipelineHint")})</option>
          </select>
        </label>
      </div>

      <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
        <span className="text-[11px] text-muted-foreground">
          {t("settings.mineru.currentVersionLabel").replace("{version}", currentVersion)}
        </span>
        <div className="flex items-center gap-2">
          {configured ? (
            <Button
              type="button"
              variant="outline"
              size="sm"
              disabled={saving}
              onClick={() => void handleClear()}
              className="text-xs text-muted-foreground hover:text-destructive"
            >
              <Trash2 className="size-3.5 mr-1" />
              {t("settings.mineru.clearBtn")}
            </Button>
          ) : null}
          <Button
            type="button"
            size="sm"
            disabled={saving || (!tokenInput.trim() && modelVersion === currentVersion)}
            onClick={() => void handleSave()}
            data-testid="mineru-save-btn"
          >
            {saving ? <Loader2 className="size-3.5 animate-spin mr-1" /> : null}
            {t("settings.mineru.saveBtn")}
          </Button>
        </div>
      </div>
    </section>
  );
}
