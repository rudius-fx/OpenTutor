import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import {
  getPersonalAiConfig,
  testPersonalAiConnection,
  updatePersonalAiConfig,
} from "@/lib/api";
import { refreshAuthRole } from "@/hooks/use-auth-role";
import { PersonalAiSection } from "./PersonalAiSection";

const stableT = (key: string) => key;

vi.mock("@/lib/i18n-context", () => ({
  useT: () => stableT,
  useTF: () => stableT,
}));

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock("@/hooks/use-auth-role", () => ({
  refreshAuthRole: vi.fn().mockResolvedValue(null),
}));

vi.mock("@/lib/api", () => ({
  getPersonalAiConfig: vi.fn(),
  updatePersonalAiConfig: vi.fn(),
  testPersonalAiConnection: vi.fn(),
}));

describe("PersonalAiSection (v0.43.0)", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    vi.mocked(getPersonalAiConfig).mockResolvedValue({
      encryption_configured: true,
      allow_shared_ai: false,
      effective_source: "none",
      effective_mineru_source: "none",
      provider: null,
      model: null,
      base_url: null,
      providers: [
        { provider: "deepseek", has_key: false, masked_key: null, default_model: "deepseek-chat" },
        { provider: "custom", has_key: false, masked_key: null, default_model: "gpt-4o-mini" },
      ],
      has_personal_llm: false,
      mineru_configured: false,
      mineru_masked_token: null,
      mineru_model_version: "vlm",
      has_personal_mineru: false,
    });
  });

  it("renders status banner and saves personal provider key then refreshes auth role", async () => {
    vi.mocked(updatePersonalAiConfig).mockResolvedValue({
      encryption_configured: true,
      allow_shared_ai: false,
      effective_source: "personal",
      effective_mineru_source: "none",
      provider: "deepseek",
      model: "deepseek-chat",
      base_url: null,
      providers: [
        { provider: "deepseek", has_key: true, masked_key: "********", default_model: "deepseek-chat" },
      ],
      has_personal_llm: true,
      mineru_configured: false,
      mineru_masked_token: null,
      mineru_model_version: "vlm",
      has_personal_mineru: false,
    });

    render(<PersonalAiSection />);

    await waitFor(() => expect(screen.getByText("personalAi.sourceNone")).toBeInTheDocument());

    fireEvent.change(screen.getByLabelText("personalAi.providerLabel"), {
      target: { value: "deepseek" },
    });
    fireEvent.change(screen.getByPlaceholderText("personalAi.apiKeyPlaceholder"), {
      target: { value: "sk-my-personal-key" },
    });
    fireEvent.click(screen.getByText("personalAi.saveLlm"));

    await waitFor(() =>
      expect(updatePersonalAiConfig).toHaveBeenCalledWith({
        provider: "deepseek",
        model: null,
        provider_keys: { deepseek: "sk-my-personal-key" },
      }),
    );
    expect(refreshAuthRole).toHaveBeenCalledTimes(1);
    expect(screen.getByText("personalAi.sourcePersonal")).toBeInTheDocument();
  });

  it("shows custom HTTPS base URL field and runs personal connection test", async () => {
    vi.mocked(testPersonalAiConnection).mockResolvedValue({
      provider: "custom",
      model: "gpt-4o-mini",
      ok: true,
      response_preview: "OK",
      usage: { input_tokens: 5, output_tokens: 2 },
    });

    render(<PersonalAiSection />);

    await waitFor(() => expect(getPersonalAiConfig).toHaveBeenCalledTimes(1));

    fireEvent.change(screen.getByLabelText("personalAi.providerLabel"), {
      target: { value: "custom" },
    });
    fireEvent.change(screen.getByPlaceholderText("https://api.example.com/v1"), {
      target: { value: "https://gateway.example.com/v1" },
    });
    fireEvent.change(screen.getByPlaceholderText("personalAi.apiKeyPlaceholder"), {
      target: { value: "sk-custom" },
    });
    fireEvent.click(screen.getByText("personalAi.testConnection"));

    await waitFor(() =>
      expect(testPersonalAiConnection).toHaveBeenCalledWith({
        provider: "custom",
        model: undefined,
        api_key: "sk-custom",
        base_url: "https://gateway.example.com/v1",
      }),
    );
  });
});
