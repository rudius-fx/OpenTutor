"use client";

import Link from "next/link";
import { ArrowLeft, Compass } from "lucide-react";
import { useT } from "@/lib/i18n-context";

export default function NotFound() {
  const t = useT();
  return (
    <main className="min-h-screen bg-background flex items-center justify-center p-6">
      <div className="w-full max-w-md rounded-2xl border border-border bg-card p-8 text-center space-y-4 card-shadow">
        <div className="mx-auto flex size-12 items-center justify-center rounded-2xl bg-muted text-muted-foreground">
          <Compass className="size-6" />
        </div>
        <p className="text-xs font-semibold uppercase tracking-widest text-muted-foreground">
          404
        </p>
        <h1 className="text-xl font-semibold text-foreground">
          {t("notFound.title")}
        </h1>
        <p className="text-sm text-muted-foreground">
          {t("notFound.desc")}
        </p>
        <div className="pt-2">
          <Link
            href="/"
            className="inline-flex items-center gap-1.5 rounded-full bg-brand px-5 py-2.5 text-sm font-medium text-brand-foreground hover:opacity-90 transition-opacity"
          >
            <ArrowLeft className="size-4" />
            {t("course.backToHome")}
          </Link>
        </div>
      </div>
    </main>
  );
}
