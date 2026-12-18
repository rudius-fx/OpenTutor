import { apiFetch } from "./fetch";
import { request } from "./client";
import type { AuthTokens } from "@/lib/auth-session";

export type UserRole = "owner" | "guest";

export interface CurrentUserInfo {
  id: string;
  email: string | null;
  name: string;
  is_active: boolean;
  role: UserRole;
}

export interface GuestSettings {
  enabled: boolean;
}

export async function getCurrentUser(): Promise<CurrentUserInfo> {
  return request("/auth/me");
}

export async function guestLogin(): Promise<AuthTokens> {
  const res = await apiFetch("/auth/guest", {
    method: "POST",
    recoverAuth: false,
  });
  const payload = (await res.json().catch(() => null)) as
    | (Partial<AuthTokens> & { detail?: string; message?: string })
    | null;
  if (!res.ok || !payload?.access_token) {
    throw new Error(payload?.detail || payload?.message || "Guest login failed");
  }
  return payload as AuthTokens;
}

export async function getGuestSettings(): Promise<GuestSettings> {
  return request("/auth/guest-settings");
}

export async function updateGuestSettings(enabled: boolean): Promise<GuestSettings> {
  return request("/auth/guest-settings", {
    method: "PUT",
    body: JSON.stringify({ enabled }),
  });
}
