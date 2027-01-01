export type { TranslateFn, TranslateFormatFn } from "@/lib/i18n-context";

export function formatDateLabel(raw: string | null, fallback: string): string {
  if (!raw) return fallback;
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return fallback;
  return d.toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    year: "numeric",
  });
}

export function getDaysLeft(raw: string | null): number | null {
  if (!raw) return null;
  const datePart = /^(\d{4})-(\d{2})-(\d{2})/.exec(raw.trim());
  let targetDayMs: number;
  if (datePart) {
    targetDayMs = new Date(
      Number(datePart[1]),
      Number(datePart[2]) - 1,
      Number(datePart[3]),
    ).getTime();
  } else {
    const parsed = new Date(raw);
    if (Number.isNaN(parsed.getTime())) return null;
    targetDayMs = new Date(
      parsed.getFullYear(),
      parsed.getMonth(),
      parsed.getDate(),
    ).getTime();
  }
  const now = new Date();
  const todayMs = new Date(now.getFullYear(), now.getMonth(), now.getDate()).getTime();
  return Math.round((targetDayMs - todayMs) / 86_400_000);
}
