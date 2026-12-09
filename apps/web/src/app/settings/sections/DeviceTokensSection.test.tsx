import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import {
  createDevicePairingCode,
  listDeviceTokens,
  revokeDeviceToken,
} from "@/lib/api/device-tokens";
import { DeviceTokensSection } from "./DeviceTokensSection";

const { stableT } = vi.hoisted(() => ({
  stableT: (key: string) => key,
}));

vi.mock("@/lib/i18n-context", () => ({
  useT: () => stableT,
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("@/lib/api/device-tokens", () => ({
  createDevicePairingCode: vi.fn(),
  listDeviceTokens: vi.fn(),
  revokeDeviceToken: vi.fn(),
}));

const mockCreateCode = vi.mocked(createDevicePairingCode);
const mockListTokens = vi.mocked(listDeviceTokens);
const mockRevokeToken = vi.mocked(revokeDeviceToken);

beforeEach(() => {
  vi.clearAllMocks();
});

describe("DeviceTokensSection", () => {
  it("renders nothing and skips API calls when auth is disabled", () => {
    const { container } = render(<DeviceTokensSection authEnabled={false} />);
    expect(container.firstChild).toBeNull();
    expect(mockListTokens).not.toHaveBeenCalled();
  });

  it("generates a pairing code and revokes an active device token", async () => {
    mockListTokens
      .mockResolvedValueOnce([
        {
          id: "tok-1",
          name: "Obsidian-PC",
          token_prefix: "ot_dev_abcd...",
          created_at: "2026-12-09T08:00:00Z",
          last_used_at: null,
          revoked_at: null,
        },
      ])
      .mockResolvedValueOnce([
        {
          id: "tok-1",
          name: "Obsidian-PC",
          token_prefix: "ot_dev_abcd...",
          created_at: "2026-12-09T08:00:00Z",
          last_used_at: null,
          revoked_at: "2026-12-09T09:00:00Z",
        },
      ]);
    mockCreateCode.mockResolvedValue({
      code: "ABCD-EFGH",
      expires_at: new Date(Date.now() + 300_000).toISOString(),
      expires_in_seconds: 300,
    });
    mockRevokeToken.mockResolvedValue(undefined);

    render(<DeviceTokensSection authEnabled />);

    expect(await screen.findByText("Obsidian-PC")).toBeInTheDocument();

    fireEvent.click(screen.getByText("settings.devices.generateCode"));
    expect(await screen.findByText("ABCD-EFGH")).toBeInTheDocument();

    fireEvent.click(screen.getByText("settings.devices.revoke"));
    await waitFor(() => {
      expect(mockRevokeToken).toHaveBeenCalledWith("tok-1");
    });
    expect(await screen.findByText("settings.devices.statusRevoked")).toBeInTheDocument();
  });
});
