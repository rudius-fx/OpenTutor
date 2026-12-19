import { describe, it, expect, vi } from "vitest";
import { render, screen } from "@/test-utils";
import { t as staticTranslate } from "@/lib/i18n";
import { SendButton } from "./send-button";

vi.mock("@/lib/i18n-context", () => ({
  useT: () => staticTranslate,
}));

describe("SendButton", () => {
  it("renders send button when not streaming", () => {
    render(
      <SendButton isStreaming={false} canSend={true} onSend={vi.fn()} onStop={vi.fn()} />
    );
    expect(screen.getByTestId("chat-send")).toBeInTheDocument();
    expect(screen.getByLabelText("发送消息")).toBeInTheDocument();
  });

  it("renders stop button when streaming", () => {
    render(
      <SendButton isStreaming={true} canSend={false} onSend={vi.fn()} onStop={vi.fn()} />
    );
    expect(screen.getByTestId("chat-stop")).toBeInTheDocument();
    expect(screen.getByLabelText("停止生成")).toBeInTheDocument();
  });

  it("disables send button when canSend is false", () => {
    render(
      <SendButton isStreaming={false} canSend={false} onSend={vi.fn()} onStop={vi.fn()} />
    );
    const btn = screen.getByTestId("chat-send");
    expect(btn).toBeDisabled();
    expect(btn).toHaveAttribute("aria-disabled", "true");
  });

  it("calls onSend when clicked", async () => {
    const onSend = vi.fn();
    const { user } = render(
      <SendButton isStreaming={false} canSend={true} onSend={onSend} onStop={vi.fn()} />
    );
    await user.click(screen.getByTestId("chat-send"));
    expect(onSend).toHaveBeenCalledOnce();
  });

  it("calls onStop when streaming and clicked", async () => {
    const onStop = vi.fn();
    const { user } = render(
      <SendButton isStreaming={true} canSend={false} onSend={vi.fn()} onStop={onStop} />
    );
    await user.click(screen.getByTestId("chat-stop"));
    expect(onStop).toHaveBeenCalledOnce();
  });
});
