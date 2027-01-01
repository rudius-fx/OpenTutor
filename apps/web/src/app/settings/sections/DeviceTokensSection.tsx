"use client";

/**
 * 设备配对与长期令牌管理板块。
 *
 * 仅在 `authEnabled === true` 时渲染与拉取列表，避免鉴权关闭时产生无意义的 503 请求。
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { Button } from "@/components/ui/button";
import {
  createDevicePairingCode,
  listDeviceTokens,
  revokeDeviceToken,
  type DevicePairingCodeResponse,
  type DeviceTokenItem,
} from "@/lib/api/device-tokens";
import { useT } from "@/lib/i18n-context";

interface DeviceTokensSectionProps {
  authEnabled?: boolean;
}

function formatDateTime(value: string | null): string {
  if (!value) return "—";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return date.toLocaleString();
}

export function DeviceTokensSection({ authEnabled }: DeviceTokensSectionProps) {
  const t = useT();
  const tRef = useRef(t);
  tRef.current = t;
  const [tokens, setTokens] = useState<DeviceTokenItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [creating, setCreating] = useState(false);
  const [revokingId, setRevokingId] = useState<string | null>(null);
  const [pairing, setPairing] = useState<DevicePairingCodeResponse | null>(null);
  const [secondsLeft, setSecondsLeft] = useState<number>(0);

  const loadTokens = useCallback(async () => {
    setLoading(true);
    try {
      const data = await listDeviceTokens();
      setTokens(Array.isArray(data) ? data : []);
    } catch (error) {
      toast.error(error instanceof Error ? error.message : tRef.current("settings.devices.loadFailed"));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    if (!authEnabled) return;
    void loadTokens();
  }, [authEnabled, loadTokens]);

  useEffect(() => {
    if (!pairing) {
      setSecondsLeft(0);
      return;
    }
    const expiresAtMs = Date.parse(pairing.expires_at);
    const computeRemaining = () => {
      if (Number.isNaN(expiresAtMs)) return 0;
      return Math.max(0, Math.ceil((expiresAtMs - Date.now()) / 1000));
    };
    setSecondsLeft(computeRemaining());
    const timer = setInterval(() => {
      setSecondsLeft(computeRemaining());
    }, 1000);
    return () => clearInterval(timer);
  }, [pairing]);

  const handleGenerateCode = useCallback(async () => {
    setCreating(true);
    try {
      const next = await createDevicePairingCode();
      setPairing(next);
      toast.success(t("settings.devices.codeGenerated"));
    } catch (error) {
      toast.error(error instanceof Error ? error.message : t("settings.devices.generateFailed"));
    } finally {
      setCreating(false);
    }
  }, [t]);

  const handleCopyCode = useCallback(async () => {
    if (!pairing) return;
    try {
      await navigator.clipboard.writeText(pairing.code);
      toast.success(t("settings.devices.copied"));
    } catch {
      toast.error(t("settings.devices.copyFailed"));
    }
  }, [pairing, t]);

  const handleRevoke = useCallback(
    async (tokenId: string) => {
      setRevokingId(tokenId);
      try {
        await revokeDeviceToken(tokenId);
        toast.success(t("settings.devices.revokedToast"));
        await loadTokens();
      } catch (error) {
        toast.error(error instanceof Error ? error.message : t("settings.devices.revokeFailed"));
      } finally {
        setRevokingId(null);
      }
    },
    [loadTokens, t],
  );

  if (!authEnabled) return null;

  const isExpired = pairing !== null && secondsLeft <= 0;

  return (
    <section data-testid="settings-device-tokens">
      <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
        <div>
          <h2 className="font-medium text-foreground">{t("settings.devices.title")}</h2>
          <p className="text-sm text-muted-foreground">{t("settings.devices.description")}</p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={() => void loadTokens()} disabled={loading}>
            {t("settings.devices.refresh")}
          </Button>
          <Button size="sm" onClick={() => void handleGenerateCode()} disabled={creating}>
            {creating ? t("settings.devices.generating") : t("settings.devices.generateCode")}
          </Button>
        </div>
      </div>

      {pairing && (
        <div
          data-testid="device-pairing-banner"
          className="mb-4 rounded-md border border-border bg-muted/40 p-4 space-y-2"
        >
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div>
              <p className="text-xs uppercase tracking-wide text-muted-foreground">
                {t("settings.devices.oneTimeCode")}
              </p>
              <p
                className={`mt-1 font-mono text-2xl font-bold tracking-widest ${
                  isExpired ? "text-muted-foreground line-through" : "text-foreground"
                }`}
              >
                {pairing.code}
              </p>
            </div>
            <Button
              variant="outline"
              size="sm"
              onClick={() => void handleCopyCode()}
              disabled={isExpired}
            >
              {t("settings.devices.copyCode")}
            </Button>
          </div>
          <p className="text-xs text-muted-foreground">
            {isExpired
              ? t("settings.devices.codeExpired")
              : t("settings.devices.codeExpiresIn").replace("{seconds}", String(secondsLeft))}
          </p>
        </div>
      )}

      <div className="rounded-md border border-border divide-y divide-border">
        {loading && tokens.length === 0 ? (
          <p className="p-4 text-sm text-muted-foreground">{t("settings.devices.loading")}</p>
        ) : tokens.length === 0 ? (
          <p className="p-4 text-sm text-muted-foreground">{t("settings.devices.empty")}</p>
        ) : (
          tokens.map((item) => {
            const revoked = Boolean(item.revoked_at);
            return (
              <div
                key={item.id}
                className="flex flex-wrap items-center justify-between gap-3 p-3"
              >
                <div className="space-y-0.5 min-w-0">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-medium text-foreground">{item.name}</span>
                    <code className="rounded bg-muted px-1.5 py-0.5 text-xs text-muted-foreground">
                      {item.token_prefix}
                    </code>
                    <span
                      className={`rounded-full px-2 py-0.5 text-[11px] font-medium ${
                        revoked
                          ? "bg-muted text-muted-foreground"
                          : "bg-success-muted text-success"
                      }`}
                    >
                      {revoked
                        ? t("settings.devices.statusRevoked")
                        : t("settings.devices.statusActive")}
                    </span>
                  </div>
                  <p className="text-xs text-muted-foreground">
                    {t("settings.devices.createdAt")}: {formatDateTime(item.created_at)}
                    {" · "}
                    {t("settings.devices.lastUsedAt")}:{" "}
                    {item.last_used_at
                      ? formatDateTime(item.last_used_at)
                      : t("settings.devices.neverUsed")}
                  </p>
                </div>

                {!revoked && (
                  <Button
                    variant="outline"
                    size="sm"
                    onClick={() => void handleRevoke(item.id)}
                    disabled={revokingId === item.id}
                  >
                    {revokingId === item.id
                      ? t("settings.devices.revoking")
                      : t("settings.devices.revoke")}
                  </Button>
                )}
              </div>
            );
          })
        )}
      </div>
    </section>
  );
}
