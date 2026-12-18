"use client";

/**
 * Sign-in page.
 *
 * The branch order is the correctness: with authentication switched off there
 * is nothing to sign in to, so leave. Then a first-run instance (nobody owns it
 * yet — with or without a passwordless user waiting to be claimed) shows the
 * create form, and only an instance that already has an owner shows the login
 * form. Getting ①②③④ out of order produces either a dead end (no form at all)
 * or a create form that the API answers with 403.
 *
 * This page must never trigger a refresh or a redirect-to-login: it is where
 * the tokens come from in the first place.
 */

import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import Link from "next/link";
import { apiFetch } from "@/lib/api/fetch";
import { saveTokens, type AuthTokens } from "@/lib/auth-session";
import { resetAuthRoleCache } from "@/hooks/use-auth-role";
import { useT } from "@/lib/i18n-context";

interface AuthStatus {
  auth_enabled: boolean;
  has_accounts: boolean;
  needs_bootstrap: boolean;
  guest_enabled?: boolean;
}

type Mode = "checking" | "login" | "create" | "disabled";

/** Only same-origin paths: an absolute URL here would be an open redirect. */
function safeNextPath(): string {
  if (typeof window === "undefined") return "/";
  const requested = new URLSearchParams(window.location.search).get("next");
  if (!requested || !requested.startsWith("/") || requested.startsWith("//")) return "/";
  if (requested.startsWith("/login")) return "/";
  return requested;
}

export default function LoginPage() {
  const t = useT();
  const router = useRouter();

  const [mode, setMode] = useState<Mode>("checking");
  const [guestEnabled, setGuestEnabled] = useState(false);
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [name, setName] = useState("");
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
        // A dead backend is not a reason to strand the user on a blank page:
        // fall through to the login form and let the submit show the error.
      }
      if (cancelled) return;

      if (status && !status.auth_enabled) {
        // No automatic redirect. This page is one end of the 401 → /login
        // bounce; if it could also send the browser home, an instance whose
        // status and data endpoints ever disagreed would ping-pong forever.
        setMode("disabled");
        return;
      }
      // No status at all (server unreachable) assumes this instance has an
      // owner: offering to create one when it might already exist is worse.
      setGuestEnabled(Boolean(status?.guest_enabled));
      setMode(status && !status.has_accounts ? "create" : "login");
    })();

    return () => {
      cancelled = true;
    };
    // Deliberately empty: the status is a one-shot lookup. Depending on
    // `router` (a fresh object under some hosts) re-ran this on every render
    // and issued the request again and again.
  }, []);

  const finish = useCallback(
    (tokens: AuthTokens) => {
      resetAuthRoleCache();
      saveTokens(tokens);
      const next = safeNextPath();
      router.replace(next);
    },
    [router],
  );

  const postJson = useCallback(
    async (path: string, body: unknown) => {
      const res = await apiFetch(path, {
        method: "POST",
        body: JSON.stringify(body),
        // The login page mints tokens; it must never try to refresh one.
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
        if (mode === "create") {
          await postJson("/auth/register", {
            email,
            password,
            name: name.trim() || "Owner",
          });
        }
        const tokens = (await postJson("/auth/login", { email, password })) as AuthTokens;
        finish(tokens);
      } catch (err) {
        const failure = err as Error & { code?: string; status?: number };
        if (failure.code === "registration_closed") {
          // Somebody else claimed the instance between page load and submit.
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
    [email, finish, mode, name, password, postJson, submitting, t],
  );

  const onGuestSignIn = useCallback(async () => {
    if (submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      const tokens = (await postJson("/auth/guest", {})) as AuthTokens;
      finish(tokens);
    } catch (err) {
      const failure = err as Error;
      setError(failure.message || t("auth.failed"));
    } finally {
      setSubmitting(false);
    }
  }, [finish, postJson, submitting, t]);

  const creating = mode === "create";
  const disabled = mode === "disabled";

  return (
    <main className="flex min-h-screen items-center justify-center bg-background px-4 py-12">
      <section className="w-full max-w-sm rounded-2xl border border-border bg-card p-6 card-shadow sm:p-8">
        <h1 className="text-lg font-semibold tracking-tight text-foreground">
          {disabled ? t("auth.disabledTitle") : creating ? t("auth.createTitle") : t("auth.signInTitle")}
        </h1>
        <p className="mt-1 text-sm text-muted-foreground">
          {disabled
            ? t("auth.disabledBody")
            : mode === "checking"
              ? t("auth.checking")
            : creating
              ? t("auth.createSubtitle")
              : t("auth.signInSubtitle")}
        </p>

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

            <label className="flex flex-col gap-1 text-sm">
              <span className="text-muted-foreground">{t("auth.email")}</span>
              <input
                type="email"
                required
                value={email}
                onChange={(e) => setEmail(e.target.value)}
                autoComplete={creating ? "username" : "username"}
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
                : creating
                  ? t("auth.createAction")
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
