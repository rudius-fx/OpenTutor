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
  allow_shared_ai?: boolean;
  has_personal_llm?: boolean;
  has_personal_mineru?: boolean;
  created_at: string | null;
  course_count: number;
}

export interface UpdateAdminUserPayload {
  role?: "admin" | "user";
  is_active?: boolean;
  allow_shared_ai?: boolean;
  name?: string;
}

export type AdminUsageCredentialFilter = "all" | "personal" | "shared";

export interface AdminUsageSummary {
  total_calls: number;
  shared_calls: number;
  personal_calls: number;
  total_tokens: number;
  total_cost_usd: number;
  shared_cost_usd: number;
  personal_cost_usd: number;
  active_users: number;
}

export interface AdminUsageUserItem {
  user_id: string;
  name: string;
  email: string | null;
  role: string;
  allow_shared_ai: boolean;
  calls: number;
  shared_calls: number;
  personal_calls: number;
  input_tokens: number;
  output_tokens: number;
  total_tokens: number;
  cost_usd: number;
  shared_cost_usd: number;
  personal_cost_usd: number;
  last_active_at: string | null;
}

export interface AdminUsageUsersResponse {
  days: number;
  credential_source: AdminUsageCredentialFilter;
  summary: AdminUsageSummary;
  users: AdminUsageUserItem[];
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

export async function getAdminUsageByUsers(
  days: number = 30,
  credentialSource: AdminUsageCredentialFilter = "all",
): Promise<AdminUsageUsersResponse> {
  const params = new URLSearchParams({
    days: String(days),
    credential_source: credentialSource,
  });
  return request(`/admin/usage/users?${params}`);
}
