"use client";

import { useCallback, useEffect, useState } from "react";
import { clearTokens, getAccessToken } from "@/lib/auth-session";
import { getCurrentUser, type UserRole } from "@/lib/api/auth";

let cachedToken: string | null = null;
let cachedRole: UserRole | null = null;
let inflightRole: Promise<UserRole> | null = null;

/**
 * 同步解析本地 Access Token 的 payload.role 作为首帧初始值，
 * 避免页面刷新首帧误触发仅管理员可调用的接口导致 403。
 */
export function decodeRoleFromAccessToken(): UserRole {
  const token = getAccessToken();
  if (!token) return "owner";
  try {
    const parts = token.split(".");
    if (parts.length < 2) return "owner";
    const base64 = parts[1].replace(/-/g, "+").replace(/_/g, "/");
    const padded = base64 + "=".repeat((4 - (base64.length % 4)) % 4);
    const json = atob(padded);
    const payload = JSON.parse(json) as { role?: string };
    return payload?.role === "guest" ? "guest" : "owner";
  } catch {
    return "owner";
  }
}

export function resetAuthRoleCache(): void {
  cachedToken = null;
  cachedRole = null;
  inflightRole = null;
}

export function useAuthRole() {
  const [role, setRole] = useState<UserRole>(() => {
    const token = getAccessToken();
    if (!token) return "owner";
    if (cachedToken === token && cachedRole) return cachedRole;
    return decodeRoleFromAccessToken();
  });

  useEffect(() => {
    const token = getAccessToken();
    if (!token || (cachedToken === token && cachedRole)) {
      return;
    }
    let cancelled = false;
    if (!inflightRole || cachedToken !== token) {
      cachedToken = token;
      inflightRole = getCurrentUser()
        .then((me) => {
          const nextRole: UserRole = me?.role === "guest" ? "guest" : "owner";
          cachedRole = nextRole;
          return nextRole;
        })
        .catch(() => decodeRoleFromAccessToken())
        .finally(() => {
          inflightRole = null;
        });
    }
    void inflightRole.then((resolved) => {
      if (!cancelled) setRole(resolved);
    });
    return () => {
      cancelled = true;
    };
  }, []);

  const exitGuestMode = useCallback(() => {
    clearTokens();
    resetAuthRoleCache();
    if (typeof window !== "undefined") {
      window.location.assign("/login");
    }
  }, []);

  return {
    role,
    isGuest: role === "guest",
    exitGuestMode,
  };
}
