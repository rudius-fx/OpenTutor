"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  listAdminUsers,
  resetAdminUserPassword,
  updateAdminUser,
  type AdminUserItem,
} from "@/lib/api";
import { useAuthRole } from "@/hooks/use-auth-role";
import { useT, useTF } from "@/lib/i18n-context";

export function UserManagementSection() {
  const t = useT();
  const tf = useTF();
  const tRef = useRef(t);
  tRef.current = t;
  const { userId } = useAuthRole();
  const [users, setUsers] = useState<AdminUserItem[]>([]);
  const [loading, setLoading] = useState(true);
  const [busyUserId, setBusyUserId] = useState<string | null>(null);
  const [resetTargetId, setResetTargetId] = useState<string | null>(null);
  const [resetPassword, setResetPassword] = useState("");

  const loadUsers = useCallback(async () => {
    setLoading(true);
    try {
      setUsers(await listAdminUsers());
    } catch (err) {
      toast.error(err instanceof Error ? err.message : tRef.current("admin.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadUsers();
  }, [loadUsers]);

  const handleToggleRole = useCallback(
    async (target: AdminUserItem) => {
      if (busyUserId) return;
      const nextRole = target.role === "admin" ? "user" : "admin";
      setBusyUserId(target.id);
      try {
        const updated = await updateAdminUser(target.id, { role: nextRole });
        setUsers((prev) => prev.map((u) => (u.id === target.id ? updated : u)));
        toast.success(t("admin.userUpdatedToast"));
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("admin.saveFailed"));
      } finally {
        setBusyUserId(null);
      }
    },
    [busyUserId, t],
  );

  const handleToggleSharedAi = useCallback(
    async (target: AdminUserItem) => {
      if (busyUserId) return;
      setBusyUserId(target.id);
      try {
        const updated = await updateAdminUser(target.id, {
          allow_shared_ai: !target.allow_shared_ai,
        });
        setUsers((prev) => prev.map((u) => (u.id === target.id ? updated : u)));
        toast.success(t("admin.userUpdatedToast"));
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("admin.saveFailed"));
      } finally {
        setBusyUserId(null);
      }
    },
    [busyUserId, t],
  );

  const handleToggleActive = useCallback(
    async (target: AdminUserItem) => {
      if (busyUserId) return;
      setBusyUserId(target.id);
      try {
        const updated = await updateAdminUser(target.id, { is_active: !target.is_active });
        setUsers((prev) => prev.map((u) => (u.id === target.id ? updated : u)));
        toast.success(t("admin.userUpdatedToast"));
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("admin.saveFailed"));
      } finally {
        setBusyUserId(null);
      }
    },
    [busyUserId, t],
  );

  const handleResetPassword = useCallback(
    async (event: React.FormEvent, targetId: string) => {
      event.preventDefault();
      if (busyUserId) return;
      if (resetPassword.length < 8) {
        toast.error(t("auth.passwordHint"));
        return;
      }
      setBusyUserId(targetId);
      try {
        await resetAdminUserPassword(targetId, resetPassword);
        toast.success(t("admin.passwordResetToast"));
        setResetTargetId(null);
        setResetPassword("");
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("admin.saveFailed"));
      } finally {
        setBusyUserId(null);
      }
    },
    [busyUserId, resetPassword, t],
  );

  return (
    <section data-testid="settings-admin-users" className="space-y-4">
      <div className="flex items-center justify-between gap-2">
        <div>
          <h2 className="font-medium text-foreground">{t("admin.usersTitle")}</h2>
          <p className="text-sm text-muted-foreground">{t("admin.usersDescription")}</p>
        </div>
        <Button
          type="button"
          variant="outline"
          size="sm"
          disabled={loading}
          onClick={() => void loadUsers()}
        >
          {t("admin.refreshUsers")}
        </Button>
      </div>

      <div className="divide-y divide-border rounded-xl border border-border bg-card">
        {loading && users.length === 0 ? (
          <div className="p-4 text-xs text-muted-foreground">{t("common.loading")}</div>
        ) : users.length === 0 ? (
          <div className="p-4 text-xs text-muted-foreground">{t("admin.usersEmpty")}</div>
        ) : (
          users.map((item) => {
            const isSelf = userId !== null && item.id === userId;
            const busy = busyUserId === item.id;
            return (
              <div key={item.id} className="space-y-2 p-4">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="space-y-0.5">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="text-sm font-medium text-foreground">{item.name}</span>
                      <span
                        className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                          item.role === "admin"
                            ? "bg-brand/15 text-brand"
                            : "bg-muted text-muted-foreground"
                        }`}
                      >
                        {item.role === "admin" ? t("settings.roleAdmin") : t("settings.roleUser")}
                      </span>
                      {!item.is_active && (
                        <span className="rounded-full bg-destructive/15 px-2 py-0.5 text-[11px] font-medium text-destructive">
                          {t("admin.userDisabled")}
                        </span>
                      )}
                      {item.has_personal_llm && (
                        <span className="rounded-full bg-emerald-500/15 px-2 py-0.5 text-[11px] font-medium text-emerald-700 dark:text-emerald-300">
                          {t("admin.badgePersonalLlm")}
                        </span>
                      )}
                      {item.has_personal_mineru && (
                        <span className="rounded-full bg-sky-500/15 px-2 py-0.5 text-[11px] font-medium text-sky-700 dark:text-sky-300">
                          {t("admin.badgePersonalMineru")}
                        </span>
                      )}
                      {isSelf && (
                        <span className="text-[11px] text-muted-foreground">
                          ({t("admin.currentAccount")})
                        </span>
                      )}
                    </div>
                    <div className="text-xs text-muted-foreground">
                      {item.email ?? t("admin.localUserEmail")} ·{" "}
                      {tf("admin.courseCount", { count: item.course_count })}
                    </div>
                  </div>

                  <div className="flex flex-wrap items-center gap-1.5">
                    {item.role !== "admin" && (
                      <Button
                        type="button"
                        variant={item.allow_shared_ai ? "default" : "outline"}
                        size="sm"
                        disabled={busy}
                        onClick={() => void handleToggleSharedAi(item)}
                      >
                        {item.allow_shared_ai
                          ? t("admin.sharedAiEnabled")
                          : t("admin.sharedAiDisabled")}
                      </Button>
                    )}
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={busy}
                      onClick={() => void handleToggleRole(item)}
                    >
                      {item.role === "admin" ? t("admin.demoteToUser") : t("admin.promoteToAdmin")}
                    </Button>
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      disabled={busy || isSelf}
                      onClick={() => void handleToggleActive(item)}
                    >
                      {item.is_active ? t("admin.disableUser") : t("admin.enableUser")}
                    </Button>
                    {!isSelf && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={busy}
                        onClick={() => {
                          setResetTargetId(resetTargetId === item.id ? null : item.id);
                          setResetPassword("");
                        }}
                      >
                        {t("admin.resetPassword")}
                      </Button>
                    )}
                  </div>
                </div>

                {resetTargetId === item.id && (
                  <form
                    className="flex flex-wrap items-center gap-2 pt-1"
                    onSubmit={(e) => void handleResetPassword(e, item.id)}
                  >
                    <input
                      type="password"
                      required
                      minLength={8}
                      value={resetPassword}
                      onChange={(e) => setResetPassword(e.target.value)}
                      placeholder={t("settings.newPasswordPlaceholder")}
                      className="h-8 flex-1 min-w-[200px] rounded-md border border-border bg-background px-2.5 text-xs text-foreground outline-none focus:border-brand"
                    />
                    <Button type="submit" size="sm" disabled={busy}>
                      {t("admin.confirmResetPassword")}
                    </Button>
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      onClick={() => setResetTargetId(null)}
                    >
                      {t("common.cancel")}
                    </Button>
                  </form>
                )}
              </div>
            );
          })
        )}
      </div>
    </section>
  );
}
