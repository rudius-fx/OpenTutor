"use client";

/**
 * Who is signed in, and the way out.
 *
 * Renders nothing when there is no account: on an instance running with
 * authentication off there is nothing to sign out of, and an "Account" heading
 * over an empty email would be noise.
 */

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { getGuestSettings, updateGuestSettings } from "@/lib/api";
import { apiFetch } from "@/lib/api/fetch";
import { clearTokens } from "@/lib/auth-session";
import { resetAuthRoleCache } from "@/hooks/use-auth-role";
import { useT } from "@/lib/i18n-context";

interface Account {
  id: string;
  email: string | null;
  name: string;
  role?: "owner" | "guest";
}

export function AccountSection() {
  const t = useT();
  const [account, setAccount] = useState<Account | null>(null);
  const [guestEnabled, setGuestEnabled] = useState(false);
  const [guestLoading, setGuestLoading] = useState(false);
  const [guestSaving, setGuestSaving] = useState(false);

  useEffect(() => {
    let cancelled = false;

    void (async () => {
      try {
        const res = await apiFetch("/auth/me");
        if (!res.ok) return;
        const body = (await res.json()) as Account;
        if (!cancelled) setAccount(body);
        if (body.role !== "guest") {
          setGuestLoading(true);
          try {
            const gs = await getGuestSettings();
            if (!cancelled) setGuestEnabled(Boolean(gs.enabled));
          } catch {
            // Ignore when auth is disabled or endpoint unavailable
          } finally {
            if (!cancelled) setGuestLoading(false);
          }
        }
      } catch {
        // No account endpoint, or no session: the section simply stays hidden.
      }
    })();

    return () => {
      cancelled = true;
    };
  }, []);

  const toggleGuestAccess = useCallback(async () => {
    if (guestSaving) return;
    const next = !guestEnabled;
    setGuestSaving(true);
    try {
      const updated = await updateGuestSettings(next);
      setGuestEnabled(Boolean(updated.enabled));
      toast.success(
        updated.enabled
          ? t("settings.guestAccessEnabledToast")
          : t("settings.guestAccessDisabledToast"),
      );
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("settings.guestAccessUpdateFailed"));
    } finally {
      setGuestSaving(false);
    }
  }, [guestEnabled, guestSaving, t]);

  const signOut = useCallback(() => {
    clearTokens();
    resetAuthRoleCache();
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

        {account.role !== "guest" && (
          <div className="mt-4 flex flex-col gap-2 border-t border-border pt-3 sm:flex-row sm:items-center sm:justify-between">
            <div className="space-y-0.5">
              <div className="text-sm font-medium text-foreground">
                {t("settings.guestAccessTitle")}
              </div>
              <p className="text-xs text-muted-foreground">
                {t("settings.guestAccessDescription")}
              </p>
            </div>
            <Button
              type="button"
              variant={guestEnabled ? "default" : "outline"}
              size="sm"
              disabled={guestLoading || guestSaving}
              onClick={() => void toggleGuestAccess()}
            >
              {guestEnabled ? t("settings.guestAccessOn") : t("settings.guestAccessOff")}
            </Button>
          </div>
        )}
      </div>
    </section>
  );
}
