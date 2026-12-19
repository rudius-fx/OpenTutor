"use client";

import { useCallback, useEffect, useState, useSyncExternalStore } from "react";
import { clearTokens, getAccessToken } from "@/lib/auth-session";
import { getCurrentUser, type UserRole } from "@/lib/api/auth";

let cachedToken: string | null = null;
let cachedRole: UserRole | null = null;
let inflightRole: Promise<UserRole> | null = null;

const emptySubscribe = () => () => {};

/**
 * 同步解析本地 Access Token 的 payload.role 作为客户端水合后的初始值，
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
  // 通过 useSyncExternalStore 保证 SSR 与首帧水合一致（roleReady=false, role="owner"），
  // 水合完成后立即切换为客户端同步解析的 token 角色，消除访客态 React #418 报错且不闪屏。
  const roleReady = useSyncExternalStore(
    emptySubscribe,
    () => true,
    () => false,
  );
  const [verifiedRole, setVerifiedRole] = useState<{ token: string; role: UserRole } | null>(null);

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
      if (!cancelled) setVerifiedRole({ token, role: resolved });
    });
    return () => {
      cancelled = true;
    };
  }, []);

  let role: UserRole = "owner";
  if (roleReady) {
    const token = getAccessToken();
    if (token) {
      if (verifiedRole && verifiedRole.token === token) {
        role = verifiedRole.role;
      } else if (cachedToken === token && cachedRole) {
        role = cachedRole;
      } else {
        role = decodeRoleFromAccessToken();
      }
    }
  }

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
    roleReady,
    exitGuestMode,
  };
}
