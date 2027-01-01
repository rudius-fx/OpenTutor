"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  getAdminUsageByUsers,
  type AdminUsageCredentialFilter,
  type AdminUsageUsersResponse,
} from "@/lib/api";
import { useT } from "@/lib/i18n-context";

const DAY_OPTIONS = [7, 30, 90] as const;
const SOURCE_OPTIONS: AdminUsageCredentialFilter[] = ["all", "shared", "personal"];

export function AdminUsageSection() {
  const t = useT();
  const tRef = useRef(t);
  tRef.current = t;
  const [days, setDays] = useState<number>(30);
  const [source, setSource] = useState<AdminUsageCredentialFilter>("all");
  const [data, setData] = useState<AdminUsageUsersResponse | null>(null);
  const [loading, setLoading] = useState(true);

  const loadUsage = useCallback(async () => {
    setLoading(true);
    try {
      setData(await getAdminUsageByUsers(days, source));
    } catch (err) {
      toast.error(err instanceof Error ? err.message : tRef.current("admin.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, [days, source]);

  useEffect(() => {
    void loadUsage();
  }, [loadUsage]);

  return (
    <section data-testid="settings-admin-usage" className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="font-medium text-foreground">{t("admin.usageTitle")}</h2>
          <p className="text-sm text-muted-foreground">{t("admin.usageDescription")}</p>
        </div>
        <div className="flex flex-wrap items-center gap-1.5">
          {DAY_OPTIONS.map((d) => (
            <Button
              key={d}
              type="button"
              size="sm"
              variant={days === d ? "default" : "outline"}
              onClick={() => setDays(d)}
            >
              {d}d
            </Button>
          ))}
          <select
            aria-label={t("admin.usageSourceFilter")}
            value={source}
            onChange={(e) => setSource(e.target.value as AdminUsageCredentialFilter)}
            className="h-8 rounded-md border border-border bg-background px-2 text-xs text-foreground outline-none focus:border-brand"
          >
            {SOURCE_OPTIONS.map((opt) => (
              <option key={opt} value={opt}>
                {opt === "all"
                  ? t("admin.usageSourceAll")
                  : opt === "shared"
                    ? t("admin.usageSourceShared")
                    : t("admin.usageSourcePersonal")}
              </option>
            ))}
          </select>
        </div>
      </div>

      {loading && !data ? (
        <div className="rounded-xl border border-border bg-card p-4 text-xs text-muted-foreground">
          {t("common.loading")}
        </div>
      ) : data ? (
        <div className="space-y-4">
          <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
            <div className="rounded-xl border border-border bg-card p-3">
              <div className="text-xs text-muted-foreground">{t("admin.usageTotalCost")}</div>
              <div className="mt-1 text-xl font-semibold text-foreground">
                ${data.summary.total_cost_usd.toFixed(4)}
              </div>
            </div>
            <div className="rounded-xl border border-border bg-card p-3">
              <div className="text-xs text-muted-foreground">{t("admin.usageSharedCost")}</div>
              <div className="mt-1 text-xl font-semibold text-brand">
                ${data.summary.shared_cost_usd.toFixed(4)}
              </div>
            </div>
            <div className="rounded-xl border border-border bg-card p-3">
              <div className="text-xs text-muted-foreground">{t("admin.usagePersonalCost")}</div>
              <div className="mt-1 text-xl font-semibold text-foreground">
                ${data.summary.personal_cost_usd.toFixed(4)}
              </div>
            </div>
            <div className="rounded-xl border border-border bg-card p-3">
              <div className="text-xs text-muted-foreground">{t("admin.usageCallsTokens")}</div>
              <div className="mt-1 text-xl font-semibold text-foreground">
                {data.summary.total_calls} / {(data.summary.total_tokens / 1000).toFixed(1)}k
              </div>
            </div>
          </div>

          <div className="overflow-x-auto rounded-xl border border-border bg-card">
            {data.users.length === 0 ? (
              <div className="p-4 text-xs text-muted-foreground">{t("admin.usageEmpty")}</div>
            ) : (
              <table className="w-full text-left text-xs">
                <thead className="border-b border-border bg-muted/40 text-muted-foreground">
                  <tr>
                    <th className="px-3 py-2 font-medium">{t("admin.usageColUser")}</th>
                    <th className="px-3 py-2 font-medium">{t("admin.usageColCalls")}</th>
                    <th className="px-3 py-2 font-medium">{t("admin.usageColTokens")}</th>
                    <th className="px-3 py-2 font-medium">{t("admin.usageColSharedCost")}</th>
                    <th className="px-3 py-2 font-medium">{t("admin.usageColPersonalCost")}</th>
                    <th className="px-3 py-2 font-medium">{t("admin.usageColTotalCost")}</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-border">
                  {data.users.map((row) => (
                    <tr key={row.user_id}>
                      <td className="px-3 py-2">
                        <div className="font-medium text-foreground">{row.name}</div>
                        <div className="text-[11px] text-muted-foreground">
                          {row.email ?? t("admin.localUserEmail")}
                        </div>
                      </td>
                      <td className="px-3 py-2 text-foreground">
                        {row.calls}{" "}
                        <span className="text-[11px] text-muted-foreground">
                          ({row.shared_calls}/{row.personal_calls})
                        </span>
                      </td>
                      <td className="px-3 py-2 text-foreground">
                        {(row.total_tokens / 1000).toFixed(1)}k
                      </td>
                      <td className="px-3 py-2 text-brand">${row.shared_cost_usd.toFixed(4)}</td>
                      <td className="px-3 py-2 text-foreground">
                        ${row.personal_cost_usd.toFixed(4)}
                      </td>
                      <td className="px-3 py-2 font-medium text-foreground">
                        ${row.cost_usd.toFixed(4)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            )}
          </div>
        </div>
      ) : null}
    </section>
  );
}
