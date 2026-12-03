// @vitest-environment jsdom
import { existsSync, readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { act } from "react";
import { createRoot } from "react-dom/client";
import { renderToStaticMarkup } from "react-dom/server";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import {
  WAREHOUSE_COORDS,
  WAREHOUSE_LOCATION,
} from "../content/warehouseLocation";
import { WarehouseLocationSection } from "./WarehouseLocationSection";

const here = dirname(fileURLToPath(import.meta.url));
const repoRoot = join(here, "..", "..", "..");

beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
});

afterEach(() => {
  vi.restoreAllMocks();
  document.body.innerHTML = "";
});

describe("WarehouseLocationSection", () => {
  it("keeps legal address in sync with backend/config/seller.py", () => {
    const sellerPy = readFileSync(
      join(repoRoot, "backend", "config", "seller.py"),
      "utf8",
    );
    expect(sellerPy).toContain(WAREHOUSE_LOCATION.legalAddress);
    expect(sellerPy).toContain(WAREHOUSE_LOCATION.companyName);
  });

  it("renders static map image, legal address, and driving/transit directions", () => {
    const html = renderToStaticMarkup(
      <MemoryRouter>
        <WarehouseLocationSection />
      </MemoryRouter>,
    );

    expect(html).toContain("Склад и схема проезда");
    expect(html).toContain(WAREHOUSE_LOCATION.legalAddress);
    expect(html).toContain(WAREHOUSE_COORDS.label);
    expect(html).toContain(WAREHOUSE_LOCATION.hours);
    expect(html).toContain("На автомобиле");
    expect(html).toContain("Общественным транспортом");
    expect(html).toContain("Пропуск на территорию");
    // Статичная карта — same-origin webp с размерами против CLS.
    expect(html).toContain('src="/home/warehouse-map.webp"');
    expect(html).toContain('width="1240"');
    expect(html).toContain('height="920"');
    expect(html).toContain('loading="lazy"');
    // Атрибуция OSM — лицензионная обязанность (ODbL), не декорация.
    expect(html).toContain("openstreetmap.org/copyright");
    expect(html).toContain('data-brand-cta="true"');
    expect(html).toContain('rel="noopener noreferrer"');
    expect(html).toContain('href="/kontakty"');
  });

  it("ships the rendered map asset in frontend/public", () => {
    // Регенерация — scripts/render-warehouse-map.py; без файла карта пустая.
    expect(
      existsSync(join(repoRoot, "frontend", "public", "home", "warehouse-map.webp")),
    ).toBe(true);
  });

  it("copies legal address to clipboard and announces status", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      value: { writeText },
      configurable: true,
    });

    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <MemoryRouter>
          <WarehouseLocationSection />
        </MemoryRouter>,
      );
    });

    const button = Array.from(container.querySelectorAll("button")).find(
      (btn) => btn.textContent?.includes("Скопировать адрес"),
    );
    expect(button).toBeDefined();

    await act(async () => {
      button?.click();
    });

    expect(writeText).toHaveBeenCalledWith(WAREHOUSE_LOCATION.legalAddress);
    expect(button?.textContent).toContain("Адрес скопирован");
    expect(container.querySelector('[role="status"]')?.textContent).toContain(
      "скопирован",
    );

    await act(async () => {
      root.unmount();
    });
  });

  it("is lazy-mounted on HomePage inside DeferredMount with #sklad anchor", () => {
    const homePage = readFileSync(
      join(here, "..", "pages", "HomePage.tsx"),
      "utf8",
    );
    expect(homePage).toContain("WarehouseLocationSection");
    expect(homePage).toContain('id="sklad"');
    expect(homePage).toContain('hashIds={["sklad"]}');
  });
});
