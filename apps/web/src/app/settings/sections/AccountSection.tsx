"use client";

/**
 * Who is signed in, and the way out.
 *
 * Renders nothing when there is no account: on an instance running with
 * authentication off there is nothing to sign out of, and an "Account" heading
 * over an empty email would be noise.
 */

import { useCallback, useEffect, useState } from "react";
import { Button } from "@/components/ui/button";
import { apiFetch } from "@/lib/api/fetch";
import { clearTokens } from "@/lib/auth-session";
import { useT } from "@/lib/i18n-context";

interface Account {
  id: string;
  email: string | null;
  name: string;
}

export function AccountSection() {
  const t = useT();
  const [account, setAccount] = useState<Account | null>(null);

  useEffect(() => {
    let cancelled = false;

    void (async () => {
      try {
        const res = await apiFetch("/auth/me");
        if (!res.ok) return;
        const body = (await res.json()) as Account;
        if (!cancelled) setAccount(body);
      } catch {
        // No account endpoint, or no session: the section simply stays hidden.
      }
    })();

    return () => {
      cancelled = true;
    };
  }, []);

  const signOut = useCallback(() => {
    clearTokens();
    // A hard navigation, not a router push: every cached page and in-flight
    // request belongs to the old session and must not survive it.
    window.location.assign("/login");
  }, []);

  if (!account?.email) return null;

  return (
    <section data-testid="settings-account">
      <div className="mb-3">
        <h2 className="font-medium text-foreground">{t("settings.account")}</h2>
        <p className="text-sm text-muted-foreground">{t("settings.accountDescription")}</p>
      </div>

      <div className="space-y-3 rounded-md border border-border p-3">
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <span className="text-xs uppercase tracking-wide text-muted-foreground">
            {t("settings.accountEmail")}
          </span>
          <span className="text-sm text-foreground">{account.email}</span>
        </div>
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <span className="text-xs uppercase tracking-wide text-muted-foreground">
            {t("settings.accountName")}
          </span>
          <span className="text-sm text-foreground">{account.name}</span>
        </div>
        <Button variant="outline" size="sm" onClick={signOut}>
          {t("settings.signOut")}
        </Button>
      </div>
    </section>
  );
}
