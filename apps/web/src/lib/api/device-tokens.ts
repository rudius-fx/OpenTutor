/**
 * 设备配对与长期设备令牌 API 客户端（供设置页管理 Obsidian 插件与本地 CLI 凭证）。
 */

import { type NullableDateTime, request } from "./client";

export interface DevicePairingCodeResponse {
  code: string;
  expires_at: string;
  expires_in_seconds: number;
}

export interface DeviceTokenItem {
  id: string;
  name: string;
  token_prefix: string;
  created_at: string;
  last_used_at: NullableDateTime;
  revoked_at: NullableDateTime;
}

export function createDevicePairingCode(): Promise<DevicePairingCodeResponse> {
  return request<DevicePairingCodeResponse>("/auth/device-pairing", {
    method: "POST",
  });
}

export function listDeviceTokens(): Promise<DeviceTokenItem[]> {
  return request<DeviceTokenItem[]>("/auth/device-tokens");
}

export function revokeDeviceToken(tokenId: string): Promise<void> {
  return request<void>(`/auth/device-tokens/${encodeURIComponent(tokenId)}`, {
    method: "DELETE",
  });
}
