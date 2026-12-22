import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { getAdminUsageByUsers } from "@/lib/api";
import { AdminUsageSection } from "./AdminUsageSection";

const stableT = (key: string) => key;

vi.mock("@/lib/i18n-context", () => ({
  useT: () => stableT,
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("@/lib/api", () => ({
  getAdminUsageByUsers: vi.fn(),
}));

describe("AdminUsageSection (v0.43.0)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getAdminUsageByUsers).mockResolvedValue({
      days: 30,
      credential_source: "all",
      summary: {
        total_calls: 12,
        shared_calls: 8,
        personal_calls: 4,
        total_tokens: 25000,
        total_cost_usd: 0.1234,
        shared_cost_usd: 0.08,
        personal_cost_usd: 0.0434,
        active_users: 1,
      },
      users: [
        {
          user_id: "u-1",
          name: "Learner B",
          email: "b@example.com",
          role: "user",
          allow_shared_ai: true,
          calls: 12,
          shared_calls: 8,
          personal_calls: 4,
          input_tokens: 15000,
          output_tokens: 10000,
          total_tokens: 25000,
          cost_usd: 0.1234,
          shared_cost_usd: 0.08,
          personal_cost_usd: 0.0434,
          last_active_at: "2026-12-22T10:00:00Z",
        },
      ],
    });
  });

  it("loads per-user usage breakdown and re-queries on filter changes", async () => {
    render(<AdminUsageSection />);

    await waitFor(() => expect(screen.getByText("Learner B")).toBeInTheDocument());
    expect(getAdminUsageByUsers).toHaveBeenCalledWith(30, "all");

    fireEvent.click(screen.getByText("7d"));
    await waitFor(() => expect(getAdminUsageByUsers).toHaveBeenCalledWith(7, "all"));

    fireEvent.change(screen.getByLabelText("admin.usageSourceFilter"), {
      target: { value: "shared" },
    });
    await waitFor(() => expect(getAdminUsageByUsers).toHaveBeenCalledWith(7, "shared"));
  });
});
