"use client";

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { Clock, RotateCcw } from "lucide-react";
import { useT } from "@/lib/i18n-context";
import {
  getSchedulingPreferences,
  updateSchedulingPreferences,
  type SchedulingPreferences,
} from "@/lib/api";

const CUTOFF_HOURS = [0, 1, 2, 3, 4, 5, 6];
const RETENTION_PRESETS = [
  { value: 0.8, label: "80%" },
  { value: 0.85, label: "85%" },
  { value: 0.9, label: "90%" },
  { value: 0.92, label: "92%" },
  { value: 0.95, label: "95%" },
];
const COMMON_TIMEZONES = [
  "Asia/Shanghai",
  "Asia/Tokyo",
  "Asia/Singapore",
  "UTC",
  "Europe/London",
  "America/New_York",
  "America/Los_Angeles",
];

export function SchedulingSettingsSection() {
  const t = useT();
  const [prefs, setPrefs] = useState<SchedulingPreferences | null>(null);
  const [cutoffHour, setCutoffHour] = useState(4);
  const [timezone, setTimezone] = useState("Asia/Shanghai");
  const [retention, setRetention] = useState(0.9);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const data = await getSchedulingPreferences();
      setPrefs(data);
      setCutoffHour(data.day_cutoff_hour);
      setTimezone(data.schedule_timezone);
      setRetention(data.default_desired_retention);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("settings.scheduling.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [t]);

  useEffect(() => {
    void load();
  }, [load]);

  const handleSave = async () => {
    setSaving(true);
    try {
      const updated = await updateSchedulingPreferences({
        day_cutoff_hour: cutoffHour,
        schedule_timezone: timezone,
        default_desired_retention: retention,
      });
      setPrefs(updated);
      toast.success(t("settings.scheduling.saved"));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("settings.scheduling.saveFailed"));
    } finally {
      setSaving(false);
    }
  };

  const handleReset = () => {
    setCutoffHour(4);
    setTimezone("Asia/Shanghai");
    setRetention(0.9);
  };

  const dirty =
    prefs != null &&
    (prefs.day_cutoff_hour !== cutoffHour ||
      prefs.schedule_timezone !== timezone ||
      Math.abs(prefs.default_desired_retention - retention) > 1e-4);

  return (
    <section
      data-testid="scheduling-settings-section"
      className="rounded-2xl border border-border bg-card p-6 card-shadow space-y-5"
    >
      <div className="flex items-start justify-between gap-3">
        <div className="space-y-1">
          <h2 className="text-base font-semibold text-foreground flex items-center gap-2">
            <Clock className="size-4 text-brand" />
            {t("settings.scheduling.title")}
          </h2>
          <p className="text-xs text-muted-foreground">
            {t("settings.scheduling.description")}
          </p>
        </div>
        <button
          type="button"
          onClick={handleReset}
          className="inline-flex items-center gap-1 rounded-lg border border-border px-2.5 py-1 text-xs text-muted-foreground hover:bg-muted hover:text-foreground transition-colors"
        >
          <RotateCcw className="size-3" />
          {t("settings.scheduling.resetDefault")}
        </button>
      </div>

      {loading ? (
        <div className="h-24 rounded-xl bg-muted/40 animate-pulse" />
      ) : (
        <div className="grid gap-5 sm:grid-cols-2">
          {/* 日切小时 */}
          <div className="space-y-1.5">
            <label
              htmlFor="scheduling-cutoff-hour"
              className="text-xs font-medium text-foreground block"
            >
              {t("settings.scheduling.cutoffHour")}
            </label>
            <select
              id="scheduling-cutoff-hour"
              value={cutoffHour}
              onChange={(e) => setCutoffHour(Number(e.target.value))}
              className="w-full rounded-xl border border-border bg-background px-3 py-2 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-brand/40"
            >
              {CUTOFF_HOURS.map((h) => (
                <option key={h} value={h}>
                  {String(h).padStart(2, "0")}:00
                </option>
              ))}
            </select>
            <p className="text-[11px] text-muted-foreground">
              {t("settings.scheduling.cutoffHourHint")}
            </p>
          </div>

          {/* 时区 */}
          <div className="space-y-1.5">
            <label
              htmlFor="scheduling-timezone"
              className="text-xs font-medium text-foreground block"
            >
              {t("settings.scheduling.timezone")}
            </label>
            <select
              id="scheduling-timezone"
              value={timezone}
              onChange={(e) => setTimezone(e.target.value)}
              className="w-full rounded-xl border border-border bg-background px-3 py-2 text-sm text-foreground focus:outline-none focus:ring-2 focus:ring-brand/40"
            >
              {!COMMON_TIMEZONES.includes(timezone) && (
                <option value={timezone}>{timezone}</option>
              )}
              {COMMON_TIMEZONES.map((tz) => (
                <option key={tz} value={tz}>
                  {tz}
                </option>
              ))}
            </select>
            <p className="text-[11px] text-muted-foreground">
              {t("settings.scheduling.timezoneHint")}
            </p>
          </div>

          {/* 默认目标保持率 */}
          <div className="space-y-2 sm:col-span-2">
            <div className="flex items-center justify-between">
              <span className="text-xs font-medium text-foreground">
                {t("settings.scheduling.retention")}
              </span>
              <span className="text-xs font-semibold text-brand tabular-nums">
                {Math.round(retention * 100)}%
              </span>
            </div>
            <div className="flex flex-wrap gap-2">
              {RETENTION_PRESETS.map((preset) => {
                const active = Math.abs(retention - preset.value) < 0.005;
                return (
                  <button
                    key={preset.value}
                    type="button"
                    onClick={() => setRetention(preset.value)}
                    aria-pressed={active}
                    className={`rounded-lg px-3 py-1.5 text-xs font-medium transition-colors ${
                      active
                        ? "bg-brand text-brand-foreground"
                        : "border border-border bg-background text-muted-foreground hover:bg-muted hover:text-foreground"
                    }`}
                  >
                    {preset.label}
                  </button>
                );
              })}
            </div>
            <p className="text-[11px] text-muted-foreground">
              {t("settings.scheduling.retentionHint")}
            </p>
          </div>
        </div>
      )}

      <div className="flex justify-end pt-1">
        <button
          type="button"
          onClick={() => void handleSave()}
          disabled={loading || saving || !dirty}
          className="h-9 rounded-full bg-brand px-5 text-xs font-medium text-brand-foreground transition-opacity hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40"
        >
          {saving ? t("settings.scheduling.saving") : t("settings.scheduling.save")}
        </button>
      </div>
    </section>
  );
}
