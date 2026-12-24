/**
 * Audit M-1 (2026-12): Webvisor must never record the client cabinet, the
 * quote-reply page, the support chat or the lead/auth forms.
 *
 * Two layers under test:
 *   1. ``ym-hide-content`` on ``#root`` while the route is /account* or /kp —
 *      covers SPA navigation into the cabinet after a public landing, where
 *      the once-only counter init can no longer help.
 *   2. ``ym-hide-content`` on the chat widget and the forms themselves —
 *      they leak PII on public pages too (Yandex masks input values inside
 *      hidden blocks, and the content is blurred).
 *
 * Source of expectations: yandex.ru/support/metrica/ru/webvisor/settings —
 * rules of a class apply to the element and all descendants; input values
 * inside a hidden block are replaced with asterisks.
 */

import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { CompareProvider } from "../compare/CompareContext";
import LoginPage from "../account/LoginPage";
import RegisterPage from "../account/RegisterPage";
import { CabinetOffer } from "../account/CabinetOffer";
import { Analytics } from "./Analytics";
import { LeadForm } from "./LeadForm";
import { SupportWidget } from "./SupportWidget";

vi.mock("../utils/siteAnalytics", () => ({ trackSitePageView: vi.fn() }));

vi.mock("../account/AuthContext", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../account/AuthContext")>();
  return {
    ...actual,
    useAccountAuth: () => ({
      session: null,
      loading: false,
      refresh: async () => {},
      logout: async () => {},
    }),
  };
});

vi.mock("../account/cabinetEnabled", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../account/cabinetEnabled")>();
  return { ...actual, useCabinetEnabled: () => true };
});

let appRoot: HTMLDivElement;
let root: Root;

function renderIntoAppRoot(route: string, ui: React.ReactNode) {
  act(() => root.render(<MemoryRouter initialEntries={[route]}>{ui}</MemoryRouter>));
}

function matchMediaStub(query: string): MediaQueryList {
  return {
    matches: false,
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  };
}

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => new Response(JSON.stringify({}), { status: 200 })),
  );
  Object.defineProperty(window, "matchMedia", { configurable: true, value: matchMediaStub });
  localStorage.clear();
  appRoot = document.createElement("div");
  appRoot.id = "root";
  document.body.appendChild(appRoot);
  root = createRoot(appRoot);
});

afterEach(() => {
  act(() => root.unmount());
  appRoot.remove();
  vi.unstubAllGlobals();
  localStorage.clear();
});

describe("route mask on #root", () => {
  it.each(["/account", "/account/quotes", "/account/profile", "/kp"])(
    "hides the whole app from webvisor on %s",
    (route) => {
      renderIntoAppRoot(route, <Analytics />);
      expect(appRoot.classList.contains("ym-hide-content")).toBe(true);
    },
  );

  it.each(["/", "/catalog", "/login", "/register", "/consultation"])(
    "leaves public %s visible",
    (route) => {
      renderIntoAppRoot(route, <Analytics />);
      expect(appRoot.classList.contains("ym-hide-content")).toBe(false);
    },
  );
});

describe("ym-hide-content on PII forms and chat", () => {
  it("masks the lead form", () => {
    renderIntoAppRoot(
      "/consultation",
      <CompareProvider>
        <LeadForm leadType="consultation" />
      </CompareProvider>,
    );
    const form = appRoot.querySelector("form");
    expect(form).not.toBeNull();
    expect(form?.classList.contains("ym-hide-content")).toBe(true);
  });

  it("masks the login page", () => {
    renderIntoAppRoot("/login", <LoginPage />);
    expect(appRoot.firstElementChild?.classList.contains("ym-hide-content")).toBe(true);
  });

  it("masks the register page", () => {
    renderIntoAppRoot("/register", <RegisterPage />);
    expect(appRoot.firstElementChild?.classList.contains("ym-hide-content")).toBe(true);
  });

  it("masks the support chat widget", async () => {
    renderIntoAppRoot("/", <SupportWidget />);
    await act(async () => {});
    expect(appRoot.firstElementChild?.classList.contains("ym-hide-content")).toBe(true);
  });

  it("keeps the client email inside a masked container in CabinetOffer", () => {
    /*
     * Positive control: the post-lead offer echoes the email as text (not in
     * an input), so the node carrying it must sit inside the mask — otherwise
     * Webvisor records it on a public page.
     */
    renderIntoAppRoot("/consultation", <CabinetOffer email="client@example.com" />);
    const strong = appRoot.querySelector("strong");
    expect(strong?.textContent).toBe("client@example.com");
    expect(strong?.closest(".ym-hide-content")).not.toBeNull();
  });
});
