import { request } from "./client";
import type { RegistrationMode } from "./auth";

export interface RegistrationSettings {
  registration_mode: RegistrationMode;
}

export interface InviteCodeItem {
  id: string;
  code: string;
  note: string | null;
  max_uses: number;
  used_count: number;
  expires_at: string | null;
  revoked_at: string | null;
  created_at: string | null;
  is_active: boolean;
}

export interface CreateInviteCodePayload {
  max_uses?: number;
  expires_in_hours?: number | null;
  note?: string | null;
}

export interface AdminUserItem {
  id: string;
  email: string | null;
  name: string;
  role: "admin" | "user";
  is_active: boolean;
  created_at: string | null;
  course_count: number;
}

export interface UpdateAdminUserPayload {
  role?: "admin" | "user";
  is_active?: boolean;
  name?: string;
}

export async function getRegistrationSettings(): Promise<RegistrationSettings> {
  return request("/admin/registration-settings");
}

export async function updateRegistrationSettings(
  registrationMode: RegistrationMode,
): Promise<RegistrationSettings> {
  return request("/admin/registration-settings", {
    method: "PUT",
    body: JSON.stringify({ registration_mode: registrationMode }),
  });
}

export async function listInviteCodes(): Promise<InviteCodeItem[]> {
  return request("/admin/invite-codes");
}

export async function createInviteCode(
  payload: CreateInviteCodePayload = {},
): Promise<InviteCodeItem> {
  return request("/admin/invite-codes", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function revokeInviteCode(codeId: string): Promise<InviteCodeItem> {
  return request(`/admin/invite-codes/${codeId}`, {
    method: "DELETE",
  });
}

export async function listAdminUsers(): Promise<AdminUserItem[]> {
  return request("/admin/users");
}

export async function updateAdminUser(
  userId: string,
  payload: UpdateAdminUserPayload,
): Promise<AdminUserItem> {
  return request(`/admin/users/${userId}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function resetAdminUserPassword(
  userId: string,
  newPassword: string,
): Promise<{ status: string; user_id: string }> {
  return request(`/admin/users/${userId}/reset-password`, {
    method: "POST",
    body: JSON.stringify({ new_password: newPassword }),
  });
}
