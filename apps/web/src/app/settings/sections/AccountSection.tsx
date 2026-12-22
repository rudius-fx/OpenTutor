"use client";

/**
 * Who is signed in, self password change, and the way out.
 *
 * Renders nothing when there is no account (e.g. AUTH_ENABLED=false local mode).
 */

import { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import { changePassword, type UserRole } from "@/lib/api";
import { apiFetch } from "@/lib/api/fetch";
import { clearTokens } from "@/lib/auth-session";
import { ttlCache } from "@/lib/cache";
import { useCourseStore } from "@/store/course";
import { resetAuthRoleCache } from "@/hooks/use-auth-role";
import { useT } from "@/lib/i18n-context";

interface Account {
  id: string;
  email: string | null;
  name: string;
  role?: UserRole;
}

export function AccountSection() {
  const t = useT();
  const [account, setAccount] = useState<Account | null>(null);
  const [showPasswordForm, setShowPasswordForm] = useState(false);
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [changingPassword, setChangingPassword] = useState(false);

  useEffect(() => {
    let cancelled = false;

    void (async () => {
      try {
        const res = await apiFetch("/auth/me", { recoverAuth: false });
        if (!res.ok) return;
        const body = (await res.json()) as Account;
        if (!cancelled) setAccount(body);
      } catch {
        // No account endpoint, or no session: section stays hidden.
      }
    })();

    return () => {
      cancelled = true;
    };
  }, []);

  const signOut = useCallback(() => {
    clearTokens();
    ttlCache.invalidateAll();
    useCourseStore.getState().resetCourses();
    resetAuthRoleCache();
    window.location.assign("/login");
  }, []);

  const handleChangePassword = useCallback(
    async (event: React.FormEvent) => {
      event.preventDefault();
      if (changingPassword) return;
      if (newPassword.length < 8) {
        toast.error(t("auth.passwordHint"));
        return;
      }
      if (newPassword !== confirmPassword) {
        toast.error(t("settings.passwordMismatch"));
        return;
      }
      setChangingPassword(true);
      try {
        await changePassword(currentPassword, newPassword);
        toast.success(t("settings.passwordChangedToast"));
        setCurrentPassword("");
        setNewPassword("");
        setConfirmPassword("");
        setShowPasswordForm(false);
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("settings.passwordChangeFailed"));
      } finally {
        setChangingPassword(false);
      }
    },
    [changingPassword, confirmPassword, currentPassword, newPassword, t],
  );

  if (!account?.email) return null;

  const roleLabel =
    account.role === "admin"
      ? t("settings.roleAdmin")
      : account.role === "guest"
        ? t("settings.roleGuest")
        : t("settings.roleUser");

  return (
    <section data-testid="settings-account">
      <div className="mb-3">
        <h2 className="font-medium text-foreground">{t("settings.account")}</h2>
        <p className="text-sm text-muted-foreground">{t("settings.accountDescription")}</p>
      </div>

      <div className="space-y-3 rounded-md border border-border p-4">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span className="text-xs uppercase tracking-wide text-muted-foreground">
            {t("settings.accountEmail")}
          </span>
          <span className="text-sm text-foreground">{account.email}</span>
          <span
            className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
              account.role === "admin"
                ? "bg-brand/15 text-brand"
                : "bg-muted text-muted-foreground"
            }`}
          >
            {roleLabel}
          </span>
        </div>
        <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
          <span className="text-xs uppercase tracking-wide text-muted-foreground">
            {t("settings.accountName")}
          </span>
          <span className="text-sm text-foreground">{account.name}</span>
        </div>

        <div className="flex flex-wrap items-center gap-2 pt-1">
          <Button variant="outline" size="sm" onClick={signOut}>
            {t("settings.signOut")}
          </Button>
          {account.role !== "guest" && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => setShowPasswordForm((prev) => !prev)}
            >
              {t("settings.changePassword")}
            </Button>
          )}
        </div>

        {showPasswordForm && account.role !== "guest" && (
          <form
            className="mt-3 space-y-2.5 border-t border-border pt-3"
            onSubmit={(e) => void handleChangePassword(e)}
          >
            <div className="grid gap-2 sm:grid-cols-3">
              <input
                type="password"
                required
                value={currentPassword}
                onChange={(e) => setCurrentPassword(e.target.value)}
                placeholder={t("settings.currentPasswordPlaceholder")}
                autoComplete="current-password"
                className="h-9 rounded-md border border-border bg-background px-2.5 text-sm text-foreground outline-none focus:border-brand"
              />
              <input
                type="password"
                required
                minLength={8}
                value={newPassword}
                onChange={(e) => setNewPassword(e.target.value)}
                placeholder={t("settings.newPasswordPlaceholder")}
                autoComplete="new-password"
                className="h-9 rounded-md border border-border bg-background px-2.5 text-sm text-foreground outline-none focus:border-brand"
              />
              <input
                type="password"
                required
                minLength={8}
                value={confirmPassword}
                onChange={(e) => setConfirmPassword(e.target.value)}
                placeholder={t("settings.confirmPasswordPlaceholder")}
                autoComplete="new-password"
                className="h-9 rounded-md border border-border bg-background px-2.5 text-sm text-foreground outline-none focus:border-brand"
              />
            </div>
            <div className="flex items-center gap-2">
              <Button type="submit" size="sm" disabled={changingPassword}>
                {changingPassword ? t("auth.submitting") : t("settings.savePassword")}
              </Button>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setShowPasswordForm(false)}
              >
                {t("common.cancel")}
              </Button>
            </div>
          </form>
        )}
      </div>
    </section>
  );
}
