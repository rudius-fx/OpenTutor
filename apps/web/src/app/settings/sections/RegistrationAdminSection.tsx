"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  createInviteCode,
  getGuestSettings,
  getRegistrationSettings,
  listInviteCodes,
  revokeInviteCode,
  updateGuestSettings,
  updateRegistrationSettings,
  type InviteCodeItem,
  type RegistrationMode,
} from "@/lib/api";
import { useT, useTF } from "@/lib/i18n-context";

const REGISTRATION_MODES: RegistrationMode[] = ["closed", "invite_only", "open"];

export function RegistrationAdminSection() {
  const t = useT();
  const tf = useTF();
  const tRef = useRef(t);
  tRef.current = t;
  const [loading, setLoading] = useState(true);
  const [registrationMode, setRegistrationMode] = useState<RegistrationMode>("invite_only");
  const [savingMode, setSavingMode] = useState(false);

  const [guestEnabled, setGuestEnabled] = useState(false);
  const [savingGuest, setSavingGuest] = useState(false);

  const [inviteCodes, setInviteCodes] = useState<InviteCodeItem[]>([]);
  const [maxUses, setMaxUses] = useState("1");
  const [expiresHours, setExpiresHours] = useState("168");
  const [note, setNote] = useState("");
  const [creatingCode, setCreatingCode] = useState(false);
  const [revokingId, setRevokingId] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [regRes, guestRes, codesRes] = await Promise.all([
        getRegistrationSettings(),
        getGuestSettings().catch(() => ({ enabled: false })),
        listInviteCodes(),
      ]);
      setRegistrationMode(regRes.registration_mode);
      setGuestEnabled(Boolean(guestRes.enabled));
      setInviteCodes(codesRes);
    } catch (err) {
      toast.error(err instanceof Error ? err.message : tRef.current("admin.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadAll();
  }, [loadAll]);

  const handleModeChange = useCallback(
    async (mode: RegistrationMode) => {
      if (savingMode || mode === registrationMode) return;
      setSavingMode(true);
      try {
        const res = await updateRegistrationSettings(mode);
        setRegistrationMode(res.registration_mode);
        toast.success(t("admin.registrationModeSaved"));
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("admin.saveFailed"));
      } finally {
        setSavingMode(false);
      }
    },
    [registrationMode, savingMode, t],
  );

  const handleToggleGuest = useCallback(async () => {
    if (savingGuest) return;
    setSavingGuest(true);
    try {
      const updated = await updateGuestSettings(!guestEnabled);
      setGuestEnabled(Boolean(updated.enabled));
      toast.success(
        updated.enabled
          ? t("settings.guestAccessEnabledToast")
          : t("settings.guestAccessDisabledToast"),
      );
    } catch (err) {
      toast.error(err instanceof Error ? err.message : t("settings.guestAccessUpdateFailed"));
    } finally {
      setSavingGuest(false);
    }
  }, [guestEnabled, savingGuest, t]);

  const handleCreateCode = useCallback(
    async (event: React.FormEvent) => {
      event.preventDefault();
      if (creatingCode) return;
      const parsedMax = Math.max(1, Math.min(1000, Number.parseInt(maxUses, 10) || 1));
      const parsedHours = expiresHours.trim()
        ? Math.max(1, Math.min(8760, Number.parseInt(expiresHours, 10) || 168))
        : null;
      setCreatingCode(true);
      try {
        const created = await createInviteCode({
          max_uses: parsedMax,
          expires_in_hours: parsedHours,
          note: note.trim() || null,
        });
        setInviteCodes((prev) => [created, ...prev]);
        setNote("");
        toast.success(tf("admin.inviteCreatedToast", { code: created.code }));
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("admin.saveFailed"));
      } finally {
        setCreatingCode(false);
      }
    },
    [creatingCode, expiresHours, maxUses, note, t, tf],
  );

  const handleCopyCode = useCallback(
    async (code: string) => {
      try {
        await navigator.clipboard.writeText(code);
        toast.success(tf("admin.inviteCopiedToast", { code }));
      } catch {
        toast.error(t("admin.copyFailed"));
      }
    },
    [t, tf],
  );

  const handleRevoke = useCallback(
    async (codeId: string) => {
      if (revokingId) return;
      setRevokingId(codeId);
      try {
        const updated = await revokeInviteCode(codeId);
        setInviteCodes((prev) => prev.map((item) => (item.id === codeId ? updated : item)));
        toast.success(t("admin.inviteRevokedToast"));
      } catch (err) {
        toast.error(err instanceof Error ? err.message : t("admin.saveFailed"));
      } finally {
        setRevokingId(null);
      }
    },
    [revokingId, t],
  );

  const modeLabel = (mode: RegistrationMode) => {
    if (mode === "closed") return t("admin.registrationMode.closed");
    if (mode === "open") return t("admin.registrationMode.open");
    return t("admin.registrationMode.inviteOnly");
  };

  return (
    <section data-testid="settings-admin-registration" className="space-y-4">
      <div>
        <h2 className="font-medium text-foreground">{t("admin.registrationTitle")}</h2>
        <p className="text-sm text-muted-foreground">{t("admin.registrationDescription")}</p>
      </div>

      <div className="space-y-4 rounded-xl border border-border bg-card p-4">
        <div className="space-y-2">
          <div className="text-sm font-medium text-foreground">
            {t("admin.registrationModeLabel")}
          </div>
          <div className="grid gap-2 sm:grid-cols-3">
            {REGISTRATION_MODES.map((mode) => {
              const active = registrationMode === mode;
              return (
                <button
                  key={mode}
                  type="button"
                  disabled={loading || savingMode}
                  onClick={() => void handleModeChange(mode)}
                  className={`rounded-lg border px-3 py-2 text-left text-xs transition-colors ${
                    active
                      ? "border-brand bg-brand/10 font-medium text-foreground"
                      : "border-border bg-background text-muted-foreground hover:bg-muted"
                  }`}
                >
                  <div>{modeLabel(mode)}</div>
                </button>
              );
            })}
          </div>
        </div>

        <div className="flex flex-col gap-2 border-t border-border pt-4 sm:flex-row sm:items-center sm:justify-between">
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
            disabled={loading || savingGuest}
            onClick={() => void handleToggleGuest()}
          >
            {guestEnabled ? t("settings.guestAccessOn") : t("settings.guestAccessOff")}
          </Button>
        </div>

        <div className="space-y-3 border-t border-border pt-4">
          <div>
            <div className="text-sm font-medium text-foreground">{t("admin.inviteCodesTitle")}</div>
            <p className="text-xs text-muted-foreground">{t("admin.inviteCodesDescription")}</p>
          </div>

          <form
            className="grid gap-2 sm:grid-cols-[100px_120px_1fr_auto]"
            onSubmit={(e) => void handleCreateCode(e)}
          >
            <input
              type="number"
              min={1}
              max={1000}
              value={maxUses}
              onChange={(e) => setMaxUses(e.target.value)}
              placeholder={t("admin.inviteMaxUsesPlaceholder")}
              title={t("admin.inviteMaxUsesPlaceholder")}
              className="h-9 rounded-md border border-border bg-background px-2.5 text-sm text-foreground outline-none focus:border-brand"
            />
            <input
              type="number"
              min={1}
              max={8760}
              value={expiresHours}
              onChange={(e) => setExpiresHours(e.target.value)}
              placeholder={t("admin.inviteExpiresHoursPlaceholder")}
              title={t("admin.inviteExpiresHoursPlaceholder")}
              className="h-9 rounded-md border border-border bg-background px-2.5 text-sm text-foreground outline-none focus:border-brand"
            />
            <input
              type="text"
              maxLength={200}
              value={note}
              onChange={(e) => setNote(e.target.value)}
              placeholder={t("admin.inviteNotePlaceholder")}
              className="h-9 rounded-md border border-border bg-background px-2.5 text-sm text-foreground outline-none focus:border-brand"
            />
            <Button type="submit" size="sm" disabled={creatingCode}>
              {creatingCode ? t("auth.submitting") : t("admin.inviteCreateAction")}
            </Button>
          </form>

          {inviteCodes.length === 0 ? (
            <p className="text-xs text-muted-foreground">{t("admin.inviteEmpty")}</p>
          ) : (
            <div className="divide-y divide-border rounded-lg border border-border">
              {inviteCodes.map((item) => (
                <div
                  key={item.id}
                  className="flex flex-wrap items-center justify-between gap-2 px-3 py-2 text-xs"
                >
                  <div className="space-y-0.5">
                    <div className="flex items-center gap-2">
                      <code className="font-mono text-sm font-semibold text-foreground">
                        {item.code}
                      </code>
                      <span
                        className={`rounded-full px-2 py-0.5 text-[10px] font-medium ${
                          item.is_active
                            ? "bg-emerald-500/15 text-emerald-700 dark:text-emerald-300"
                            : "bg-muted text-muted-foreground"
                        }`}
                      >
                        {item.is_active ? t("admin.statusActive") : t("admin.statusInactive")}
                      </span>
                      <span className="text-muted-foreground">
                        {item.used_count}/{item.max_uses}
                      </span>
                    </div>
                    {item.note && <p className="text-muted-foreground">{item.note}</p>}
                  </div>
                  <div className="flex items-center gap-1.5">
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      onClick={() => void handleCopyCode(item.code)}
                    >
                      {t("admin.copyCode")}
                    </Button>
                    {item.is_active && (
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        disabled={revokingId === item.id}
                        onClick={() => void handleRevoke(item.id)}
                      >
                        {t("admin.revokeCode")}
                      </Button>
                    )}
                  </div>
                </div>
              ))}
            </div>
          )}
        </div>
      </div>
    </section>
  );
}
