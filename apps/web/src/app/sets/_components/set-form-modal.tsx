"use client";

import { useEffect, useState } from "react";
import { X } from "lucide-react";
import { Button } from "@/components/ui/button";
import { useT } from "@/lib/i18n-context";
import type {
  ProblemSetCreatePayload,
  ProblemSetOrganizationMode,
  ProblemSetSummary,
  ProblemSetUpdatePayload,
  ProblemSetVisibility,
} from "@/lib/api";

interface SetFormModalProps {
  mode: "create" | "edit";
  initial?: ProblemSetSummary | null;
  isAdmin: boolean;
  onClose: () => void;
  onSubmit: (payload: ProblemSetCreatePayload | ProblemSetUpdatePayload) => Promise<void>;
}

const MODES: ProblemSetOrganizationMode[] = ["flat", "workbook", "past_papers"];

export function SetFormModal({
  mode,
  initial,
  isAdmin,
  onClose,
  onSubmit,
}: SetFormModalProps) {
  const t = useT();
  const [title, setTitle] = useState(initial?.title ?? "");
  const [description, setDescription] = useState(initial?.description ?? "");
  const [orgMode, setOrgMode] = useState<ProblemSetOrganizationMode>(
    (initial?.organization_mode as ProblemSetOrganizationMode) || "flat",
  );
  const [visibility, setVisibility] = useState<ProblemSetVisibility>(
    (initial?.visibility as ProblemSetVisibility) || "private",
  );
  const [tagsText, setTagsText] = useState((initial?.tags ?? []).join(", "));
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    const cleanedTitle = title.trim();
    if (!cleanedTitle || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const tags = tagsText
        .split(/[,，]/)
        .map((s) => s.trim())
        .filter(Boolean);
      await onSubmit({
        title: cleanedTitle,
        description: description.trim() || null,
        organization_mode: orgMode,
        visibility,
        tags,
      });
      onClose();
    } catch (err) {
      setError(err instanceof Error ? err.message : t("workshop.actionFailed"));
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4 backdrop-blur-xs"
      onClick={onClose}
      onKeyDown={(e) => { if (e.key === "Escape") onClose(); }}
    >
      <div
        role="dialog"
        aria-modal="true"
        aria-label={mode === "create" ? t("workshop.createTitle") : t("workshop.editTitle")}
        className="w-full max-w-lg rounded-2xl border border-border bg-card p-6 shadow-xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between gap-2 pb-4 border-b border-border/60">
          <h2 className="text-base font-semibold text-foreground">
            {mode === "create" ? t("workshop.createTitle") : t("workshop.editTitle")}
          </h2>
          <button
            type="button"
            onClick={onClose}
            aria-label={t("common.close")}
            className="rounded-lg p-1 text-muted-foreground hover:bg-muted/60 hover:text-foreground"
          >
            <X className="size-4" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="mt-4 space-y-4">
          <div className="space-y-1.5">
            <label className="text-xs font-medium text-foreground">
              {t("workshop.fieldTitle")}
            </label>
            <input
              type="text"
              required
              maxLength={200}
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder={t("workshop.fieldTitlePlaceholder")}
              className="w-full rounded-xl border border-border bg-background px-3 py-2 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-brand/40"
            />
          </div>

          <div className="space-y-1.5">
            <label className="text-xs font-medium text-foreground">
              {t("workshop.fieldDescription")}
            </label>
            <textarea
              rows={3}
              value={description}
              onChange={(e) => setDescription(e.target.value)}
              placeholder={t("workshop.fieldDescriptionPlaceholder")}
              className="w-full rounded-xl border border-border bg-background px-3 py-2 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-brand/40"
            />
          </div>

          <div className="space-y-1.5">
            <label className="text-xs font-medium text-foreground">
              {t("workshop.fieldMode")}
            </label>
            <div className="grid grid-cols-1 gap-2 sm:grid-cols-3">
              {MODES.map((m) => (
                <button
                  key={m}
                  type="button"
                  onClick={() => setOrgMode(m)}
                  className={`rounded-xl border p-2.5 text-left transition-colors ${
                    orgMode === m
                      ? "border-brand bg-brand/10 text-foreground"
                      : "border-border bg-background/60 text-muted-foreground hover:bg-muted/40"
                  }`}
                >
                  <div className="text-xs font-semibold text-foreground">
                    {t(`workshop.mode.${m}`)}
                  </div>
                  <div className="mt-0.5 text-[11px] leading-snug text-muted-foreground">
                    {t(`workshop.modeDesc.${m}`)}
                  </div>
                </button>
              ))}
            </div>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="space-y-1.5">
              <label className="text-xs font-medium text-foreground">
                {t("workshop.fieldVisibility")}
              </label>
              <select
                value={visibility}
                onChange={(e) => setVisibility(e.target.value as ProblemSetVisibility)}
                className="w-full rounded-xl border border-border bg-background px-3 py-2 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-brand/40"
              >
                <option value="private">{t("visibility.private")}</option>
                <option value="internal_public">{t("visibility.internalPublic")}</option>
                {(isAdmin || initial?.visibility === "guest_public") && (
                  <option value="guest_public" disabled={!isAdmin}>
                    {t("visibility.guestPublic")}
                  </option>
                )}
              </select>
            </div>

            <div className="space-y-1.5">
              <label className="text-xs font-medium text-foreground">
                {t("workshop.fieldTags")}
              </label>
              <input
                type="text"
                value={tagsText}
                onChange={(e) => setTagsText(e.target.value)}
                placeholder={t("workshop.fieldTagsPlaceholder")}
                className="w-full rounded-xl border border-border bg-background px-3 py-2 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-brand/40"
              />
            </div>
          </div>

          {error && (
            <div className="rounded-xl bg-destructive/10 px-3 py-2 text-xs text-destructive">
              {error}
            </div>
          )}

          <div className="flex justify-end gap-2 pt-2">
            <Button type="button" variant="outline" size="sm" onClick={onClose}>
              {t("common.cancel")}
            </Button>
            <Button type="submit" size="sm" disabled={submitting || !title.trim()}>
              {submitting ? t("common.saving") : t("common.save")}
            </Button>
          </div>
        </form>
      </div>
    </div>
  );
}
