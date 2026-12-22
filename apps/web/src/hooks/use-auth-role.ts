"use client";

import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import { clearTokens, getAccessToken } from "@/lib/auth-session";
import { getCurrentUser, type CurrentUserInfo, type UserRole } from "@/lib/api/auth";
import { ttlCache } from "@/lib/cache";
import { useCourseStore } from "@/store/course";

const LOCAL_PROBE_KEY = "__local_probe__";

let cachedKey: string | null = null;
let cachedRole: UserRole | null = null;
let cachedUser: CurrentUserInfo | null = null;
let inflightMe: Promise<{ role: UserRole; user: CurrentUserInfo | null }> | null = null;

const emptySubscribe = () => () => {};

function normalizeRole(raw: string | undefined | null): UserRole {
  if (raw === "admin") return "admin";
  if (raw === "guest") return "guest";
  return "user";
}

/**
 * 同步解析本地 Access Token 的 payload.role 作为客户端水合后的首帧初始值。
 * - 显式含 role="admin" / "user" / "guest" 时直接采用；
 * - 旧版 JWT 缺失 role claim 时按 Fail-Closed 策略先返回 "user"（避免首帧误触发管理员 403），
 *   随后由 `/auth/me` 拉取真实角色并恢复管理视图；
 * - 无 token 时返回 "user"（单机无鉴权模式将通过静默 `/auth/me` 探测确认 "admin"）。
 */
export function decodeRoleFromAccessToken(): UserRole {
  const token = getAccessToken();
  if (!token) return "user";
  try {
    const parts = token.split(".");
    if (parts.length < 2) return "user";
    const base64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = base64 + "=".repeat((4 - (base64.length % 4)) % 4);
    const json = atob(padded);
    const payload = JSON.parse(json) as { role?: string };
    return normalizeRole(payload?.role);
  } catch {
    return "user";
  }
}

export function resetAuthRoleCache(): void {
  cachedKey = null;
  cachedRole = null;
  cachedUser = null;
  inflightMe = null;
}

function isOnLoginPage(): boolean {
  if (typeof window === "undefined") return false;
  return window.location.pathname.startsWith("/login");
}

export function useAuthRole() {
  const hydrated = useSyncExternalStore(
    emptySubscribe,
    () => true,
    () => false,
  );
  const [verified, setVerified] = useState<{
    key: string;
    role: UserRole;
    user: CurrentUserInfo | null;
  } | null>(null);

  useEffect(() => {
    if (!hydrated) return;
    const token = getAccessToken();

    // 登录页无 token 时不做静默探测
    if (!token && isOnLoginPage()) {
      return;
    }

    const key = token ?? LOCAL_PROBE_KEY;
    if (cachedKey === key && cachedRole !== null) {
      setVerified({ key, role: cachedRole, user: cachedUser });
      return;
    }

    let cancelled = false;
    if (!inflightMe || cachedKey !== key) {
      cachedKey = key;
      const req = token
        ? getCurrentUser({ silent: true })
        : getCurrentUser({ recoverAuth: false, silent: true });
      inflightMe = req
        .then((me) => {
          const nextRole = normalizeRole(me?.role);
          cachedRole = nextRole;
          cachedUser = me ?? null;
          return { role: nextRole, user: cachedUser };
        })
        .catch(() => {
          const fallbackRole: UserRole = token ? decodeRoleFromAccessToken() : "user";
          cachedRole = fallbackRole;
          cachedUser = null;
          return { role: fallbackRole, user: null };
        })
        .finally(() => {
          inflightMe = null;
        });
    }

    void inflightMe.then((resolved) => {
      if (!cancelled) {
        setVerified({ key, role: resolved.role, user: resolved.user });
      }
    });

    return () => {
      cancelled = true;
    };
  }, [hydrated]);

  let role: UserRole = "user";
  let user: CurrentUserInfo | null = null;
  let roleReady = false;

  if (hydrated) {
    const token = getAccessToken();
    const key = token ?? LOCAL_PROBE_KEY;

    if (verified && verified.key === key) {
      role = verified.role;
      user = verified.user;
      roleReady = true;
    } else if (cachedKey === key && cachedRole !== null) {
      role = cachedRole;
      user = cachedUser;
      roleReady = true;
    } else if (token) {
      role = decodeRoleFromAccessToken();
      roleReady = true;
    } else if (isOnLoginPage()) {
      role = "user";
      roleReady = true;
    } else {
      // 无 token 且不在登录页：等待静默探测完成，避免单机模式首帧误判普通用户
      role = "user";
      roleReady = false;
    }
  }

  const exitGuestMode = useCallback(() => {
    clearTokens();
    ttlCache.invalidateAll();
    useCourseStore.getState().resetCourses();
    resetAuthRoleCache();
    if (typeof window !== "undefined") {
      window.location.assign("/login");
    }
  }, []);

  return {
    role,
    user,
    userId: user?.id ?? null,
    isAdmin: role === "admin",
    isGuest: role === "guest",
    roleReady,
    exitGuestMode,
  };
}
