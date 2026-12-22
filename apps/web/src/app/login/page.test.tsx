import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { apiFetch } from "@/lib/api/fetch";
import { saveTokens } from "@/lib/auth-session";
import LoginPage from "./page";

const { MESSAGES } = vi.hoisted(() => ({
  MESSAGES: {
    "auth.signInTitle": "Sign in",
    "auth.signInSubtitle": "Enter the account that owns this instance.",
    "auth.createTitle": "Create your account",
    "auth.createSubtitle": "This instance has no owner yet.",
    "auth.checking": "Checking…",
    "auth.name": "Name",
    "auth.email": "Email",
    "auth.password": "Password",
    "auth.passwordHint": "At least 8 characters.",
    "auth.signInAction": "Sign in",
    "auth.createAction": "Create account and sign in",
    "auth.submitting": "Working…",
    "auth.failed": "Something went wrong. Try again.",
    "auth.invalidCredentials": "Wrong email or password.",
    "auth.registrationClosed": "This instance already has an owner — sign in instead.",
    "auth.disabledTitle": "Sign-in is switched off",
    "auth.disabledBody": "This instance runs without authentication.",
    "auth.goHome": "Continue to the app",
    "auth.or": "or",
    "auth.guestSignInAction": "Continue as Guest",
    "auth.guestSignInHint": "Browse public courses without signing in.",
  } as Record<string, string>,
}));

vi.mock("@/lib/i18n-context", () => ({
  useT: () => (key: string) => MESSAGES[key] ?? key,
}));

vi.mock("@/lib/api/fetch", () => ({ apiFetch: vi.fn() }));

vi.mock("@/lib/auth-session", () => ({ saveTokens: vi.fn() }));

const mockReplace = vi.fn();
// A stable object, as `useRouter` provides: a fresh one per render would make
// the page's `[router]` effect dependency change and re-run the status call.
const router = {
  replace: mockReplace,
  push: vi.fn(),
  back: vi.fn(),
  forward: vi.fn(),
  refresh: vi.fn(),
  prefetch: vi.fn(),
};
vi.mock("next/navigation", () => ({
  useRouter: () => router,
}));

const mockApiFetch = vi.mocked(apiFetch);

function jsonResponse(data: unknown, status = 200): Response {
  return new Response(JSON.stringify(data), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function status(body: {
  auth_enabled: boolean;
  has_accounts: boolean;
  needs_bootstrap: boolean;
  guest_enabled?: boolean;
  registration_mode?: "closed" | "invite_only" | "open";
}) {
  return jsonResponse(body);
}

const FRESH_INSTANCE = { auth_enabled: true, has_accounts: false, needs_bootstrap: false };
const WAITING_FOR_OWNER = { auth_enabled: true, has_accounts: false, needs_bootstrap: true };
const HAS_OWNER = { auth_enabled: true, has_accounts: true, needs_bootstrap: false };

function fillCredentials(email = "owner@example.com", password = "correct horse") {
  fireEvent.change(screen.getByLabelText("Email"), { target: { value: email } });
  fireEvent.change(screen.getByLabelText("Password"), { target: { value: password } });
}

beforeEach(() => {
  mockApiFetch.mockReset();
  mockReplace.mockReset();
  vi.mocked(saveTokens).mockReset();
  window.history.replaceState({}, "", "/login");
});

describe("LoginPage — which form to show", () => {
  it("explains that sign-in is off instead of bouncing the browser home", async () => {
    mockApiFetch.mockResolvedValueOnce(
      status({ auth_enabled: false, has_accounts: false, needs_bootstrap: false }),
    );

    render(<LoginPage />);

    // A redirect here would be one half of an infinite bounce: /login → / ,
    // and every 401 on / sends it straight back.
    expect(await screen.findByText("Sign-in is switched off")).toBeInTheDocument();
    expect(mockReplace).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: "Sign in" })).not.toBeInTheDocument();
  });

  it("offers the create form on a brand new install with no users at all", async () => {
    mockApiFetch.mockResolvedValueOnce(status(FRESH_INSTANCE));

    render(<LoginPage />);

    expect(await screen.findByText("Create your account")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Create account and sign in" })).toBeInTheDocument();
  });

  it("offers the create form when a passwordless owner is waiting to be claimed", async () => {
    mockApiFetch.mockResolvedValueOnce(status(WAITING_FOR_OWNER));

    render(<LoginPage />);

    expect(await screen.findByText("Create your account")).toBeInTheDocument();
  });

  it("offers the login form once an owner exists", async () => {
    mockApiFetch.mockResolvedValueOnce(status(HAS_OWNER));

    render(<LoginPage />);

    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
    expect(screen.queryByText("Create your account")).not.toBeInTheDocument();
  });

  it("falls back to the login form when the status cannot be read", async () => {
    mockApiFetch.mockRejectedValueOnce(new TypeError("Failed to fetch"));

    render(<LoginPage />);

    // Offering to create an account that may already exist is the worse guess.
    expect(await screen.findByRole("button", { name: "Sign in" })).toBeInTheDocument();
  });
});

describe("LoginPage — submitting", () => {
  it("registers, then signs in, then returns to where the user was", async () => {
    window.history.replaceState({}, "", "/login?next=%2Fcourse%2Fabc%3Ftab%3Dquiz");
    mockApiFetch
      .mockResolvedValueOnce(status(FRESH_INSTANCE))
      .mockResolvedValueOnce(jsonResponse({ id: "u1", email: "owner@example.com", name: "Owner" }, 201))
      .mockResolvedValueOnce(jsonResponse({ access_token: "access-1", refresh_token: "refresh-1" }));

    render(<LoginPage />);
    await screen.findByText("Create your account");
    fillCredentials();
    fireEvent.click(screen.getByRole("button", { name: "Create account and sign in" }));

    await waitFor(() => expect(mockReplace).toHaveBeenCalledWith("/course/abc?tab=quiz"));

    const paths = mockApiFetch.mock.calls.map((call) => call[0]);
    expect(paths).toEqual(["/auth/status", "/auth/register", "/auth/login"]);
    expect(saveTokens).toHaveBeenCalledWith({ access_token: "access-1", refresh_token: "refresh-1" });
  });

  it("never lets the page try to refresh its own token", async () => {
    mockApiFetch.mockResolvedValueOnce(status(HAS_OWNER));
    mockApiFetch.mockResolvedValueOnce(jsonResponse({ access_token: "a", refresh_token: "r" }));

    render(<LoginPage />);
    await screen.findByRole("button", { name: "Sign in" });
    fillCredentials();
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    await waitFor(() => expect(mockReplace).toHaveBeenCalledWith("/"));

    for (const call of mockApiFetch.mock.calls) {
      expect(call[1]).toMatchObject({ recoverAuth: false });
    }
  });

  it("explains a wrong password instead of printing the raw status", async () => {
    mockApiFetch
      .mockResolvedValueOnce(status(HAS_OWNER))
      .mockResolvedValueOnce(jsonResponse({ detail: "Invalid credentials" }, 401));

    render(<LoginPage />);
    await screen.findByRole("button", { name: "Sign in" });
    fillCredentials("owner@example.com", "wrong");
    fireEvent.click(screen.getByRole("button", { name: "Sign in" }));

    expect(await screen.findByText("Wrong email or password.")).toBeInTheDocument();
    expect(saveTokens).not.toHaveBeenCalled();
    expect(mockReplace).not.toHaveBeenCalled();
  });

  it("switches to the login form when the instance was claimed in another tab", async () => {
    mockApiFetch
      .mockResolvedValueOnce(status(FRESH_INSTANCE))
      .mockResolvedValueOnce(jsonResponse({ code: "registration_closed" }, 403));

    render(<LoginPage />);
    await screen.findByText("Create your account");
    fillCredentials();
    fireEvent.click(screen.getByRole("button", { name: "Create account and sign in" }));

    expect(
      await screen.findByText("This instance already has an owner — sign in instead."),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Sign in" })).toBeInTheDocument();
  });

  it("hides the guest entry button when guest_enabled is false or omitted", async () => {
    mockApiFetch.mockResolvedValueOnce(status(HAS_OWNER));

    render(<LoginPage />);
    await screen.findByRole("button", { name: "Sign in" });

    expect(screen.queryByRole("button", { name: "Continue as Guest" })).not.toBeInTheDocument();
  });

  it("shows the guest entry button and signs in passwordlessly when guest_enabled is true", async () => {
    mockApiFetch
      .mockResolvedValueOnce(status({ ...HAS_OWNER, guest_enabled: true }))
      .mockResolvedValueOnce(jsonResponse({ access_token: "guest-a", refresh_token: "guest-r" }));

    render(<LoginPage />);
    const guestBtn = await screen.findByRole("button", { name: "Continue as Guest" });
    fireEvent.click(guestBtn);

    await waitFor(() => expect(saveTokens).toHaveBeenCalledWith({ access_token: "guest-a", refresh_token: "guest-r" }));
    expect(mockReplace).toHaveBeenCalledWith("/sets");
    expect(mockApiFetch).toHaveBeenLastCalledWith(
      "/auth/guest",
      expect.objectContaining({ method: "POST", recoverAuth: false }),
    );
  });

  it("supports invite-only registration tab and submits invite_code", async () => {
    mockApiFetch
      .mockResolvedValueOnce(status({ ...HAS_OWNER, registration_mode: "invite_only" }))
      .mockResolvedValueOnce(jsonResponse({ id: "u2", email: "bob@example.com", name: "Bob", role: "user" }, 201))
      .mockResolvedValueOnce(jsonResponse({ access_token: "bob-a", refresh_token: "bob-r" }));

    render(<LoginPage />);
    const registerTab = await screen.findByRole("button", { name: "auth.tabRegister" });
    fireEvent.click(registerTab);

    const inviteInput = await screen.findByLabelText("auth.inviteCode");
    fireEvent.change(inviteInput, { target: { value: "OT-ABCD-1234" } });
    fillCredentials("bob@example.com", "password1234");
    fireEvent.click(screen.getByRole("button", { name: "auth.registerAction" }));

    await waitFor(() =>
      expect(saveTokens).toHaveBeenCalledWith({ access_token: "bob-a", refresh_token: "bob-r" }),
    );
    const registerCall = mockApiFetch.mock.calls.find(([path]) => path === "/auth/register");
    expect(registerCall).toBeDefined();
    expect(JSON.parse(String(registerCall?.[1]?.body))).toEqual(
      expect.objectContaining({
        email: "bob@example.com",
        invite_code: "OT-ABCD-1234",
      }),
    );
  });

  it("hides registration tab and displays closed notice when registration_mode is closed", async () => {
    mockApiFetch.mockResolvedValueOnce(status({ ...HAS_OWNER, registration_mode: "closed" }));

    render(<LoginPage />);
    await screen.findByRole("button", { name: "Sign in" });

    expect(screen.queryByRole("button", { name: "auth.tabRegister" })).not.toBeInTheDocument();
    expect(screen.getByText("auth.registrationClosedNotice")).toBeInTheDocument();
  });
});
