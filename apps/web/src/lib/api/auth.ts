import { request } from "./client";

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

const inFlightCurrentUser = new Map<string, Promise<CurrentUserInfo>>();

export async function getCurrentUser(options?: {
  recoverAuth?: boolean;
  silent?: boolean;
}): Promise<CurrentUserInfo> {
  const key = `${options?.recoverAuth ?? ""}:${options?.silent ?? ""}`;
  const existing = inFlightCurrentUser.get(key);
  if (existing) return existing;
  const promise = request<CurrentUserInfo>("/auth/me", options).finally(() => {
    inFlightCurrentUser.delete(key);
  });
  inFlightCurrentUser.set(key, promise);
  return promise;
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

export async function getGuestSettings(): Promise<GuestSettings> {
  return request("/auth/guest-settings");
}

export async function updateGuestSettings(enabled: boolean): Promise<GuestSettings> {
  return request("/auth/guest-settings", {
    method: "PUT",
    body: JSON.stringify({ enabled }),
  });
}
