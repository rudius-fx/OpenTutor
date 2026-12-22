"use client";

import { useId, useState, useMemo, useRef, useEffect } from "react";
import { Check, ChevronDown, Plus, Tag, X } from "lucide-react";
import { createSourceLabel, type SourceLabelItem } from "@/lib/api";
import { useT } from "@/lib/i18n-context";

interface SourceLabelComboboxProps {
  courseId: string;
  labels: SourceLabelItem[];
  value: string;
  onChange: (value: string) => void;
  onLabelsUpdated?: (labels: SourceLabelItem[]) => void;
  allowCreate?: boolean;
  disabled?: boolean;
  ariaLabel?: string;
  triggerTestId?: string;
  placeholder?: string;
  emptyOptionLabel?: string;
  className?: string;
}

/**
 * 课程出处标签下拉选择 + 允许新建（防止同源多名）。
 */
export function SourceLabelCombobox({
  courseId,
  labels,
  value,
  onChange,
  onLabelsUpdated,
  allowCreate = true,
  disabled = false,
  ariaLabel,
  triggerTestId,
  placeholder,
  emptyOptionLabel,
  className = "",
}: SourceLabelComboboxProps) {
  const t = useT();
  const listboxId = useId();
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState("");
  const [creating, setCreating] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (disabled) setOpen(false);
  }, [disabled]);

  useEffect(() => {
    if (!open) return;
    const onOutside = (e: MouseEvent) => {
      if (containerRef.current && !containerRef.current.contains(e.target as Node)) {
        setOpen(false);
      }
    };
    window.addEventListener("mousedown", onOutside);
    return () => window.removeEventListener("mousedown", onOutside);
  }, [open]);

  const trimmedQuery = query.trim();
  const filtered = useMemo(() => {
    if (!trimmedQuery) return labels;
    const low = trimmedQuery.toLowerCase();
    return labels.filter((item) => item.label.toLowerCase().includes(low));
  }, [labels, trimmedQuery]);

  const exactExists = useMemo(
    () => labels.some((item) => item.label.toLowerCase() === trimmedQuery.toLowerCase()),
    [labels, trimmedQuery],
  );

  const handleCreate = async () => {
    if (disabled || !trimmedQuery || creating) return;
    setCreating(true);
    try {
      const res = await createSourceLabel(courseId, trimmedQuery);
      onLabelsUpdated?.(res.labels);
      onChange(res.label);
      setQuery("");
      setOpen(false);
    } catch {
      // 回退：仍允许选中该字符串
      onChange(trimmedQuery);
      setQuery("");
      setOpen(false);
    } finally {
      setCreating(false);
    }
  };

  return (
    <div ref={containerRef} className={`relative ${className}`}>
      <div
        role="combobox"
        aria-expanded={open && !disabled}
        aria-controls={listboxId}
        aria-disabled={disabled || undefined}
        aria-label={ariaLabel}
        data-testid={triggerTestId}
        className={`flex h-9 w-full items-center gap-1.5 rounded-lg border border-border bg-background px-2.5 text-xs text-foreground transition-colors ${
          disabled
            ? "opacity-50 cursor-not-allowed"
            : "cursor-pointer hover:border-brand/60"
        }`}
        onClick={() => {
          if (disabled) return;
          setOpen((v) => !v);
        }}
      >
        <Tag className="size-3.5 shrink-0 text-muted-foreground" />
        <span className={`flex-1 truncate ${value ? "text-foreground" : "text-muted-foreground"}`}>
          {value || placeholder || t("bank.sourceLabelPlaceholder")}
        </span>
        {value && (
          <button
            type="button"
            disabled={disabled}
            aria-label={t("bank.clearSourceLabel")}
            onClick={(e) => {
              e.stopPropagation();
              if (disabled) return;
              onChange("");
            }}
            className="rounded p-0.5 text-muted-foreground hover:text-foreground disabled:pointer-events-none"
          >
            <X className="size-3" />
          </button>
        )}
        <ChevronDown className="size-3.5 shrink-0 text-muted-foreground" />
      </div>

      {open && !disabled && (
        <div
          id={listboxId}
          className="absolute z-50 mt-1 w-full min-w-[220px] rounded-xl border border-border bg-popover p-1.5 shadow-lg space-y-1"
        >
          <input
            type="text"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && allowCreate && trimmedQuery && !exactExists) {
                e.preventDefault();
                void handleCreate();
              }
            }}
            placeholder={
              allowCreate
                ? t("bank.sourceLabelSearchOrCreate")
                : t("bank.sourceLabelSearch")
            }
            autoFocus
            className="h-8 w-full rounded-lg border border-border bg-background px-2.5 text-xs focus:outline-none focus:ring-1 focus:ring-brand"
          />

          <div className="max-h-48 overflow-y-auto space-y-0.5">
            {emptyOptionLabel && (
              <button
                type="button"
                onClick={() => {
                  onChange("");
                  setOpen(false);
                }}
                className={`flex w-full items-center justify-between rounded-lg px-2.5 py-1.5 text-left text-xs hover:bg-muted ${
                  !value ? "bg-brand/10 text-brand font-medium" : "text-foreground"
                }`}
              >
                <span>{emptyOptionLabel}</span>
                {!value && <Check className="size-3.5" />}
              </button>
            )}

            {filtered.map((item) => {
              const selected = item.label === value;
              return (
                <button
                  key={item.label}
                  type="button"
                  onClick={() => {
                    onChange(item.label);
                    setQuery("");
                    setOpen(false);
                  }}
                  className={`flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs hover:bg-muted ${
                    selected ? "bg-brand/10 text-brand font-medium" : "text-foreground"
                  }`}
                >
                  <span className="truncate">{item.label}</span>
                  <span className="flex items-center gap-1 shrink-0 text-[11px] text-muted-foreground">
                    {item.count > 0 && <span>({item.count})</span>}
                    {selected && <Check className="size-3.5 text-brand" />}
                  </span>
                </button>
              );
            })}

            {filtered.length === 0 && !trimmedQuery && (
              <div className="px-2.5 py-2 text-[11px] text-muted-foreground">
                {t("bank.sourceLabelEmpty")}
              </div>
            )}
          </div>

          {allowCreate && trimmedQuery && !exactExists && (
            <button
              type="button"
              disabled={creating}
              onClick={() => void handleCreate()}
              className="flex w-full items-center gap-1.5 rounded-lg border border-dashed border-brand/50 bg-brand/5 px-2.5 py-1.5 text-xs font-medium text-brand hover:bg-brand/10"
            >
              <Plus className="size-3.5 shrink-0" />
              <span className="truncate">
                {t("bank.sourceLabelCreateAction")}: &ldquo;{trimmedQuery}&rdquo;
              </span>
            </button>
          )}
        </div>
      )}
    </div>
  );
}
