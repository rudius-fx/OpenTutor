import { describe, expect, it, vi, beforeEach } from "vitest";
import { render, screen, waitFor } from "@testing-library/react";
import { getHealthStatus, getLlmRuntimeConfig } from "@/lib/api";
import SettingsPage from "./page";

let mockAuthState = {
  role: "user" as "admin" | "user" | "guest",
  isAdmin: false,
  isGuest: false,
  roleReady: true,
  user: null,
  userId: "u-1",
  exitGuestMode: vi.fn(),
};

const stableRouter = { push: vi.fn(), replace: vi.fn() };
const stableT = (key: string) => key;

vi.mock("next/navigation", () => ({
  useRouter: () => stableRouter,
}));

vi.mock("@/lib/i18n-context", () => ({
  useT: () => stableT,
  useTF: () => stableT,
}));

vi.mock("@/hooks/use-auth-role", () => ({
  useAuthRole: () => mockAuthState,
}));

vi.mock("@/lib/api", () => ({
  getHealthStatus: vi.fn(),
  getLlmRuntimeConfig: vi.fn(),
}));

vi.mock("./sections", () => ({
  RuntimeStatusSection: () => <div data-testid="mock-runtime-status" />,
  ProviderConnectionsSection: () => <div data-testid="mock-providers" />,
  MinerUSection: () => <div data-testid="mock-mineru" />,
  OllamaSection: () => <div data-testid="mock-ollama" />,
  AppearanceSection: () => <div data-testid="mock-appearance" />,
  NotificationsSection: () => <div data-testid="mock-notifications" />,
  UsageSection: () => <div data-testid="mock-usage" />,
  DataExportSection: () => <div data-testid="mock-export" />,
  TemplatesSection: () => <div data-testid="mock-templates" />,
  AccountSection: () => <div data-testid="mock-account" />,
  DeviceTokensSection: () => <div data-testid="mock-devices" />,
  SchedulingSettingsSection: () => <div data-testid="mock-scheduling" />,
  RegistrationAdminSection: () => <div data-testid="mock-admin-registration" />,
  UserManagementSection: () => <div data-testid="mock-admin-users" />,
  PersonalAiSection: () => <div data-testid="mock-personal-ai" />,
  AdminUsageSection: () => <div data-testid="mock-admin-usage" />,
}));

vi.mock("@/components/shared/runtime-alert", () => ({
  RuntimeAlert: () => <div data-testid="mock-runtime-alert" />,
}));

describe("SettingsPage role split (v0.42.0)", () => {
  beforeEach(() => {
    vi.mocked(getHealthStatus).mockReset().mockResolvedValue({
      status: "ok",
      version: "0.42.0",
      database: "ok",
      llm_providers: [],
      llm_primary: null,
      llm_required: false,
      llm_available: true,
      llm_status: "ready",
      llm_provider_health: {},
      deployment_mode: "multi_user",
      auth_enabled: true,
      code_sandbox_backend: "process",
      code_sandbox_runtime: "python",
      code_sandbox_runtime_available: true,
    });
    vi.mocked(getLlmRuntimeConfig).mockReset().mockResolvedValue({
      provider: "openai",
      model: "gpt-4o-mini",
      llm_required: false,
      providers: [],
      mineru_configured: false,
      mineru_model_version: "vlm",
    });
  });

  it("hides AI and Admin sections and never fetches runtime config for normal users", async () => {
    mockAuthState = {
      role: "user",
      isAdmin: false,
      isGuest: false,
      roleReady: true,
      user: null,
      userId: "u-normal",
      exitGuestMode: vi.fn(),
    };

    render(<SettingsPage />);

    await waitFor(() => expect(getHealthStatus).toHaveBeenCalledTimes(1));
    expect(getLlmRuntimeConfig).not.toHaveBeenCalled();
    expect(screen.queryByTestId("mock-providers")).not.toBeInTheDocument();
    expect(screen.queryByTestId("mock-admin-registration")).not.toBeInTheDocument();
    expect(screen.queryByTestId("mock-admin-users")).not.toBeInTheDocument();
    expect(screen.queryByTestId("mock-admin-usage")).not.toBeInTheDocument();
    expect(screen.getByTestId("mock-personal-ai")).toBeInTheDocument();
    expect(screen.getByTestId("mock-account")).toBeInTheDocument();
  });

  it("renders AI and Admin sections and loads runtime config for administrators", async () => {
    mockAuthState = {
      role: "admin",
      isAdmin: true,
      isGuest: false,
      roleReady: true,
      user: null,
      userId: "u-admin",
      exitGuestMode: vi.fn(),
    };

    render(<SettingsPage />);

    await waitFor(() => expect(getLlmRuntimeConfig).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId("mock-providers")).toBeInTheDocument();
    expect(screen.getByTestId("mock-admin-registration")).toBeInTheDocument();
    expect(screen.getByTestId("mock-admin-users")).toBeInTheDocument();
    expect(screen.getByTestId("mock-admin-usage")).toBeInTheDocument();
    expect(screen.getByTestId("mock-personal-ai")).toBeInTheDocument();
  });

  it("defers mounting settings sections while roleReady is false to avoid guest 403 bursts", () => {
    mockAuthState = {
      role: "user",
      isAdmin: false,
      isGuest: false,
      roleReady: false,
      user: null,
      userId: "",
      exitGuestMode: vi.fn(),
    };

    render(<SettingsPage />);

    expect(screen.getByTestId("settings-loading")).toBeInTheDocument();
    expect(screen.queryByTestId("mock-personal-ai")).not.toBeInTheDocument();
    expect(screen.queryByTestId("mock-usage")).not.toBeInTheDocument();
    expect(screen.queryByTestId("mock-notifications")).not.toBeInTheDocument();
    expect(getHealthStatus).not.toHaveBeenCalled();
  });
});
