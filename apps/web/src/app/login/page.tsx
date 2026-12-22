"use client";

/**
 * Sign-in & registration page (v0.42.0 multi-user 3-tier registration).
 *
 * Branch order:
 * 1. auth_enabled === false -> disabled view (no redirect ping-pong).
 * 2. !has_accounts -> bootstrap first administrator (no invite code required).
 * 3. has_accounts -> login form, plus registration tab when registration_mode is
 *    "invite_only" (requires invite code) or "open".
 * 4. guest_enabled -> guest sign-in button.
 */

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { apiFetch } from "@/lib/api/fetch";
import type { AuthStatus, RegistrationMode } from "@/lib/api/auth";
import { saveTokens, type AuthTokens } from "@/lib/auth-session";
import { ttlCache } from "@/lib/cache";
import { useCourseStore } from "@/store/course";
import { resetAuthRoleCache } from "@/hooks/use-auth-role";
import { useT } from "@/lib/i18n-context";

type Mode = "checking" | "login" | "bootstrap" | "register" | "disabled";

/** Only same-origin paths: an absolute URL here would be an open redirect. */
function safeNextPath(defaultNext = "/"): string {
  if (typeof window === "undefined") return defaultNext;
  const requested = new URLSearchParams(window.location.search).get("next");
  if (!requested || !requested.startsWith("/") || requested.startsWith("//")) return defaultNext;
  if (requested.startsWith("/login")) return defaultNext;
  return requested;
}

export default function LoginPage() {
  const t = useT();
  const router = useRouter();

  const [mode, setMode] = useState<Mode>("checking");
  const [hasAccounts, setHasAccounts] = useState(true);
  const [registrationMode, setRegistrationMode] = useState<RegistrationMode>("closed");
  const [guestEnabled, setGuestEnabled] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
  const [inviteCode, setInviteCode] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState(false);

  useEffect(() => {
    let cancelled = false;

    void (async () => {
      let status: AuthStatus | null = null;
      try {
        const res = await apiFetch("/auth/status", { recoverAuth: false });
        if (res.ok) status = (await res.json()) as AuthStatus;
      } catch {
        // Fall through to login form when backend is temporarily unreachable.
      }
      if (cancelled) return;

      if (status && !status.auth_enabled) {
        setMode("disabled");
        return;
      }

      const accountsExist = status ? Boolean(status.has_accounts) : true;
      const regMode: RegistrationMode = status?.registration_mode ?? "closed";
      setHasAccounts(accountsExist);
      setRegistrationMode(regMode);
      setGuestEnabled(Boolean(status?.guest_enabled));
      setMode(!accountsExist ? "bootstrap" : "login");
    })();

    return () => {
      cancelled = true;
    };
  }, []);

  const finish = useCallback(
    (tokens: AuthTokens, defaultNext = "/") => {
      ttlCache.invalidateAll();
      useCourseStore.getState().resetCourses();
      resetAuthRoleCache();
      saveTokens(tokens);
      const next = safeNextPath(defaultNext);
      router.replace(next);
    },
    [router],
  );

  const postJson = useCallback(
    async (path: string, body: unknown) => {
      const res = await apiFetch(path, {
        method: "POST",
        body: JSON.stringify(body),
        recoverAuth: false,
      });
      const payload = (await res.json().catch(() => null)) as
        | (Partial<AuthTokens> & { detail?: string; message?: string; code?: string })
        | null;
      if (!res.ok) {
        const detail = payload?.detail ?? payload?.message;
        throw Object.assign(new Error(detail || t("auth.failed")), {
          code: payload?.code,
          status: res.status,
        });
      }
      return payload;
    },
    [t],
  );

  const onSubmit = useCallback(
    async (event: React.FormEvent) => {
      event.preventDefault();
      if (submitting) return;
      setSubmitting(true);
      setError(null);

      try {
        if (mode === "bootstrap" || mode === "register") {
          const payload: Record<string, string> = {
            email,
            password,
            name: name.trim() || (mode === "bootstrap" ? "Owner" : email.split("@")[0] || "Learner"),
          };
          if (mode === "register" && registrationMode === "invite_only") {
            payload.invite_code = inviteCode.trim();
          }
          await postJson("/auth/register", payload);
        }
        const tokens = (await postJson("/auth/login", { email, password })) as AuthTokens;
        finish(tokens);
      } catch (err) {
        const failure = err as Error & { code?: string; status?: number };
        if (failure.code === "registration_closed") {
          setRegistrationMode("closed");
          setHasAccounts(true);
          setMode("login");
          setError(t("auth.registrationClosed"));
        } else if (failure.status === 401) {
          setError(t("auth.invalidCredentials"));
        } else {
          setError(failure.message || t("auth.failed"));
        }
      } finally {
        setSubmitting(false);
      }
    },
    [email, finish, inviteCode, mode, name, password, postJson, registrationMode, submitting, t],
  );

  const onGuestSignIn = useCallback(async () => {
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const tokens = (await postJson("/auth/guest", {})) as AuthTokens;
      const requested = safeNextPath("/sets");
      const guestTarget = requested === "/sets" || requested.startsWith("/sets/") ? requested : "/sets";
      finish(tokens, guestTarget);
    } catch (err) {
      const failure = err as Error;
      setError(failure.message || t("auth.failed"));
    } finally {
      setSubmitting(false);
    }
  }, [finish, postJson, submitting, t]);

  const creating = mode === "bootstrap" || mode === "register";
  const disabled = mode === "disabled";
  const canSwitchToRegister = hasAccounts && registrationMode !== "closed";
  const needsInviteCode = mode === "register" && registrationMode === "invite_only";

  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-4 py-12">
      <section className="w-full max-w-sm rounded-2xl border border-border bg-card p-6 card-shadow sm:p-8">
        <h1 className="text-lg font-semibold tracking-tight text-foreground">
          {disabled
            ? t("auth.disabledTitle")
            : mode === "bootstrap"
              ? t("auth.createTitle")
              : mode === "register"
                ? t("auth.registerTitle")
                : t("auth.signInTitle")}
        </h1>
        <p className="mt-1 text-sm text-muted-foreground">
          {disabled
            ? t("auth.disabledBody")
            : mode === "checking"
              ? t("auth.checking")
              : mode === "bootstrap"
                ? t("auth.createSubtitle")
                : mode === "register"
                  ? registrationMode === "invite_only"
                    ? t("auth.registerInviteSubtitle")
                    : t("auth.registerOpenSubtitle")
                  : t("auth.signInSubtitle")}
        </p>

        {canSwitchToRegister && mode !== "checking" && mode !== "disabled" && (
          <div className="mt-4 grid grid-cols-2 rounded-xl border border-border bg-muted/40 p-1 text-xs font-medium">
            <button
              type="button"
              onClick={() => {
                setMode("login");
                setError(null);
              }}
              className={`rounded-lg py-1.5 transition-colors ${
                mode === "login"
                  ? "bg-card text-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground"
              }`}
            >
              {t("auth.tabLogin")}
            </button>
            <button
              type="button"
              onClick={() => {
                setMode("register");
                setError(null);
              }}
              className={`rounded-lg py-1.5 transition-colors ${
                mode === "register"
                  ? "bg-card text-foreground shadow-xs"
                  : "text-muted-foreground hover:text-foreground"
              }`}
            >
              {t("auth.tabRegister")}
            </button>
          </div>
        )}

        {hasAccounts && registrationMode === "closed" && mode === "login" && (
          <p className="mt-3 rounded-lg border border-border/70 bg-muted/30 px-3 py-2 text-xs text-muted-foreground">
            {t("auth.registrationClosedNotice")}
          </p>
        )}

        {mode !== "checking" && mode !== "disabled" && (
          <form className="mt-6 flex flex-col gap-4" onSubmit={(e) => void onSubmit(e)}>
            {creating && (
              <label className="flex flex-col gap-1 text-sm">
                <span className="text-muted-foreground">{t("auth.name")}</span>
                <input
                  value={name}
                  onChange={(e) => setName(e.target.value)}
                  placeholder={t("auth.namePlaceholder")}
                  autoComplete="name"
                  maxLength={100}
                  className="h-10 rounded-lg border border-border bg-background px-3 text-sm text-foreground outline-none focus:border-brand"
                />
              </label>
            )}

            {needsInviteCode && (
              <label className="flex flex-col gap-1 text-sm">
                <span className="text-muted-foreground">{t("auth.inviteCode")}</span>
                <input
                  required
                  value={inviteCode}
                  onChange={(e) => setInviteCode(e.target.value)}
                  placeholder={t("auth.inviteCodePlaceholder")}
                  maxLength={64}
                  className="h-10 rounded-lg border border-border bg-background px-3 font-mono text-sm uppercase text-foreground outline-none focus:border-brand"
                />
              </label>
            )}

            <label className="flex flex-col gap-1 text-sm">
              <span className="text-muted-foreground">{t("auth.email")}</span>
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                autoComplete="username"
                autoFocus
                className="h-10 rounded-lg border border-border bg-background px-3 text-sm text-foreground outline-none focus:border-brand"
              />
            </label>

            <label className="flex flex-col gap-1 text-sm">
              <span className="text-muted-foreground">{t("auth.password")}</span>
              <input
                type="password"
                required
                minLength={creating ? 8 : undefined}
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                autoComplete={creating ? "new-password" : "current-password"}
                className="h-10 rounded-lg border border-border bg-background px-3 text-sm text-foreground outline-none focus:border-brand"
              />
            </label>

            {creating && (
              <p className="text-xs text-muted-foreground">{t("auth.passwordHint")}</p>
            )}

            {error && (
              <p className="rounded-lg bg-destructive/5 px-3 py-2 text-sm text-destructive">
                {error}
              </p>
            )}

            <button
              type="submit"
              disabled={submitting}
              className="h-10 rounded-full bg-brand text-sm font-medium text-brand-foreground transition-all hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-40"
            >
              {submitting
                ? t("auth.submitting")
                : mode === "bootstrap"
                  ? t("auth.createAction")
                  : mode === "register"
                    ? t("auth.registerAction")
                    : t("auth.signInAction")}
            </button>

            {mode === "login" && guestEnabled && (
              <>
                <div className="relative my-1 flex items-center justify-center">
                  <span className="h-px w-full bg-border" />
                  <span className="bg-card px-2 text-xs text-muted-foreground">
                    {t("auth.or")}
                  </span>
                  <span className="h-px w-full bg-border" />
                </div>
                <button
                  type="button"
                  disabled={submitting}
                  onClick={() => void onGuestSignIn()}
                  className="h-10 rounded-full border border-border bg-background text-sm font-medium text-foreground transition-colors hover:bg-muted disabled:cursor-not-allowed disabled:opacity-40"
                >
                  {t("auth.guestSignInAction")}
                </button>
                <p className="text-center text-xs text-muted-foreground">
                  {t("auth.guestSignInHint")}
                </p>
              </>
            )}
          </form>
        )}

        {disabled && (
          <Link
            href="/"
            className="mt-6 flex h-10 items-center justify-center rounded-full border border-border text-sm text-muted-foreground transition-colors hover:bg-muted hover:text-foreground"
          >
            {t("auth.goHome")}
          </Link>
        )}
      </section>
    </main>
  );
}
