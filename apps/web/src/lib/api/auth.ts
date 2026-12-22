import { apiFetch } from "./fetch";
import { request } from "./client";
import type { AuthTokens } from "@/lib/auth-session";

export type UserRole = "admin" | "user" | "guest";
export type RegistrationMode = "closed" | "invite_only" | "open";

export interface AuthStatus {
  auth_enabled: boolean;
  has_accounts: boolean;
  needs_bootstrap: boolean;
  guest_enabled: boolean;
  registration_mode: RegistrationMode;
}

export interface CurrentUserInfo {
  id: string;
  email: string | null;
  name: string;
  is_active: boolean;
  role: UserRole;
  allow_shared_ai?: boolean;
  has_personal_llm?: boolean;
  has_personal_mineru?: boolean;
  ai_available?: boolean;
}

export interface GuestSettings {
  enabled: boolean;
}

export async function getCurrentUser(options?: {
  recoverAuth?: boolean;
  silent?: boolean;
}): Promise<CurrentUserInfo> {
  return request("/auth/me", options);
}

export async function changePassword(
  currentPassword: string,
  newPassword: string,
): Promise<{ status: string }> {
  return request("/auth/change-password", {
    method: "POST",
    body: JSON.stringify({
      current_password: currentPassword,
      new_password: newPassword,
    }),
  });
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
