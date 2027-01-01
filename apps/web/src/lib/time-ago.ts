/** 相对时间格式化助手（支持中英文 i18n）。 */

type TranslateFn = (key: string) => string;
type TranslateFormatFn = (
  key: string,
  params: Record<string, string | number>,
) => string;

function interpolate(
  template: string,
  params: Record<string, string | number>,
): string {
  return template.replace(/\{(\w+)\}/g, (_, k: string) =>
    params[k] != null ? String(params[k]) : `{${k}}`,
  );
}

export function formatTimeAgo(
  iso: string | null | undefined,
  t: TranslateFn,
  tf?: TranslateFormatFn,
): string {
  if (!iso) return "";
  const ts = new Date(iso).getTime();
  if (Number.isNaN(ts)) return "";
  const diffMs = Math.max(0, Date.now() - ts);
  const mins = Math.floor(diffMs / 60_000);
  if (mins < 1) return t("time.justNow");
  const fmt = (key: string, count: number) =>
    tf ? tf(key, { count }) : interpolate(t(key), { count });
  if (mins < 60) return fmt("time.minutesAgo", mins);
  const hours = Math.floor(mins / 60);
  if (hours < 24) return fmt("time.hoursAgo", hours);
  const days = Math.floor(hours / 24);
  return fmt("time.daysAgo", days);
}
