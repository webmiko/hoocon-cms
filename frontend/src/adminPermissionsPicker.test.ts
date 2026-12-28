import { readFileSync } from "node:fs";
import { resolve } from "node:path";

import { afterEach, describe, expect, it, vi } from "vitest";

const SOURCE = readFileSync(
  resolve(__dirname, "../../backend/static/admin/js/hoocon-admin-permissions.js"),
  "utf8",
);

function evaluateScript(): void {
  new Function(SOURCE)();
}

function permissionPickerMarkup(): string {
  return `
    <details class="hoocon-perm-picker__fold" data-hoocon-perm-fold>
      <summary>
        <span class="hoocon-perm-picker__fold-count" data-hoocon-perm-count>Не назначены</span>
      </summary>
      <div class="hoocon-perm-picker__fold-body">
        <div class="hoocon-perm-picker" data-hoocon-perm-picker>
          <input type="search" class="hoocon-perm-picker__filter" data-hoocon-perm-filter>
          <details class="hoocon-perm-picker__app" open data-hoocon-perm-app>
            <summary class="hoocon-perm-picker__app-title">CRM</summary>
            <div class="hoocon-perm-picker__app-body">
              <div class="hoocon-perm-picker__bulk" data-hoocon-perm-bulk>
                <input type="checkbox" class="hoocon-perm-picker__bulk-toggle" data-hoocon-perm-bulk-action="view">
                <input type="checkbox" class="hoocon-perm-picker__bulk-toggle" data-hoocon-perm-bulk-action="all">
              </div>
              <section class="hoocon-perm-picker__model" data-hoocon-perm-model>
                <h4 class="hoocon-perm-picker__model-title">Лиды</h4>
                <ul>
                  <li data-hoocon-perm-item data-hoocon-perm-action="view">
                    <label><input type="checkbox" name="user_permissions" value="1"><span>Просмотр лида</span></label>
                  </li>
                  <li data-hoocon-perm-item data-hoocon-perm-action="view">
                    <label><input type="checkbox" name="user_permissions" value="2"><span>Просмотр компании</span></label>
                  </li>
                  <li data-hoocon-perm-item data-hoocon-perm-action="add">
                    <label><input type="checkbox" name="user_permissions" value="3"><span>Добавление лида</span></label>
                  </li>
                </ul>
              </section>
            </div>
          </details>
          <details class="hoocon-perm-picker__app" data-hoocon-perm-app>
            <summary class="hoocon-perm-picker__app-title">Каталог</summary>
            <div class="hoocon-perm-picker__app-body">
              <div class="hoocon-perm-picker__bulk" data-hoocon-perm-bulk>
                <input type="checkbox" class="hoocon-perm-picker__bulk-toggle" data-hoocon-perm-bulk-action="all">
              </div>
              <section class="hoocon-perm-picker__model" data-hoocon-perm-model>
                <h4 class="hoocon-perm-picker__model-title">Приводы</h4>
                <ul>
                  <li data-hoocon-perm-item data-hoocon-perm-action="other">
                    <label><input type="checkbox" name="user_permissions" value="4"><span>Настройка каталога</span></label>
                  </li>
                </ul>
              </section>
            </div>
          </details>
        </div>
      </div>
    </details>`;
}

function mountPermissionsPicker(evaluations = 1): void {
  document.body.innerHTML = permissionPickerMarkup();
  for (let index = 0; index < evaluations; index += 1) {
    evaluateScript();
  }
}

function requiredElement<T extends Element>(selector: string, root: ParentNode = document): T {
  const element = root.querySelector<T>(selector);
  if (!element) {
    throw new Error(`Missing element: ${selector}`);
  }
  return element;
}

function appBlocks(): HTMLDetailsElement[] {
  return Array.from(document.querySelectorAll<HTMLDetailsElement>("[data-hoocon-perm-app]"));
}

function counter(): HTMLElement {
  return requiredElement<HTMLElement>("[data-hoocon-perm-count]");
}

function permissionBox(value: string): HTMLInputElement {
  return requiredElement<HTMLInputElement>(`input[name="user_permissions"][value="${value}"]`);
}

function bulkToggle(appBlock: HTMLDetailsElement, action: string): HTMLInputElement {
  return requiredElement<HTMLInputElement>(`[data-hoocon-perm-bulk-action="${action}"]`, appBlock);
}

function setFilter(value: string): void {
  const filter = requiredElement<HTMLInputElement>("[data-hoocon-perm-filter]");
  filter.value = value;
  filter.dispatchEvent(new Event("input", { bubbles: true }));
}

afterEach(() => {
  vi.restoreAllMocks();
  document.body.innerHTML = "";
});

describe("hoocon-admin-permissions picker", () => {
  it("stays idempotent when evaluated twice", () => {
    mountPermissionsPicker(2);
    expect(document.documentElement.getAttribute("data-hoocon-perm-delegated")).toBe("1");

    const [crmApp] = appBlocks();
    const viewToggle = bulkToggle(crmApp, "view");
    viewToggle.checked = true;
    const dispatchSpy = vi.spyOn(EventTarget.prototype, "dispatchEvent");
    viewToggle.dispatchEvent(new Event("change", { bubbles: true }));

    const changeDispatches = dispatchSpy.mock.calls.filter(([event]) => event.type === "change");
    expect(changeDispatches).toHaveLength(3);
    expect(permissionBox("1").checked).toBe(true);
    expect(permissionBox("2").checked).toBe(true);
    expect(counter().textContent).toBe("Выбрано: 2");
  });

  it("updates fold count from individual checkbox changes", () => {
    mountPermissionsPicker();
    expect(counter().textContent).toBe("Не назначены");
    expect(counter().classList.contains("hoocon-perm-picker__fold-count--active")).toBe(false);

    permissionBox("1").click();
    expect(counter().textContent).toBe("Выбрано: 1");
    expect(counter().classList.contains("hoocon-perm-picker__fold-count--active")).toBe(true);

    permissionBox("3").click();
    expect(counter().textContent).toBe("Выбрано: 2");

    permissionBox("1").click();
    permissionBox("3").click();
    expect(counter().textContent).toBe("Не назначены");
    expect(counter().classList.contains("hoocon-perm-picker__fold-count--active")).toBe(false);
  });

  it("syncs bulk toggles, item checkboxes, and fold count", () => {
    mountPermissionsPicker();
    const [crmApp] = appBlocks();
    const viewToggle = bulkToggle(crmApp, "view");
    const allToggle = bulkToggle(crmApp, "all");

    viewToggle.click();
    expect(permissionBox("1").checked).toBe(true);
    expect(permissionBox("2").checked).toBe(true);
    expect(permissionBox("3").checked).toBe(false);
    expect(viewToggle.checked).toBe(true);
    expect(viewToggle.indeterminate).toBe(false);
    expect(allToggle.checked).toBe(false);
    expect(allToggle.indeterminate).toBe(true);
    expect(counter().textContent).toBe("Выбрано: 2");

    allToggle.click();
    expect(permissionBox("1").checked).toBe(true);
    expect(permissionBox("2").checked).toBe(true);
    expect(permissionBox("3").checked).toBe(true);
    expect(allToggle.checked).toBe(true);
    expect(allToggle.indeterminate).toBe(false);
    expect(counter().textContent).toBe("Выбрано: 3");

    viewToggle.click();
    expect(permissionBox("1").checked).toBe(false);
    expect(permissionBox("2").checked).toBe(false);
    expect(permissionBox("3").checked).toBe(true);
    expect(viewToggle.checked).toBe(false);
    expect(allToggle.indeterminate).toBe(true);
    expect(counter().textContent).toBe("Выбрано: 1");
  });

  it("filters by app, model, and action text and restores pre-filter open state", () => {
    mountPermissionsPicker();
    const [crmApp, catalogApp] = appBlocks();
    const catalogItem = requiredElement<HTMLElement>("[data-hoocon-perm-item]", catalogApp);
    expect(crmApp.open).toBe(true);
    expect(catalogApp.open).toBe(false);

    setFilter("crm");
    expect(crmApp.hidden).toBe(false);
    expect(catalogApp.hidden).toBe(true);
    setFilter("");
    expect(crmApp.open).toBe(true);
    expect(catalogApp.open).toBe(false);

    setFilter("приводы");
    expect(crmApp.hidden).toBe(true);
    expect(catalogApp.hidden).toBe(false);
    expect(catalogApp.open).toBe(true);
    expect(catalogItem.hidden).toBe(false);
    setFilter("");
    expect(catalogApp.open).toBe(false);

    setFilter("настройка");
    expect(catalogApp.hidden).toBe(false);
    expect(catalogApp.open).toBe(true);
    expect(catalogItem.hidden).toBe(false);
    setFilter("");
    expect(crmApp.open).toBe(true);
    expect(catalogApp.open).toBe(false);
    expect(catalogApp.hasAttribute("data-hoocon-perm-pre-filter-open")).toBe(false);
  });

  it("filters work-label markup without fold or model titles", () => {
    document.body.innerHTML = `
      <div class="hoocon-perm-picker" data-hoocon-perm-picker>
        <input type="search" data-hoocon-perm-filter>
        <details class="hoocon-perm-picker__app" data-hoocon-perm-app>
          <summary class="hoocon-perm-picker__app-title">Очередь</summary>
          <div class="hoocon-perm-picker__app-body">
            <section class="hoocon-perm-picker__model" data-hoocon-perm-model>
              <ul>
                <li data-hoocon-perm-item>
                  <label><input type="checkbox" name="work_labels" value="11"><span>Новая заявка</span></label>
                </li>
              </ul>
            </section>
          </div>
        </details>
      </div>`;
    expect(() => evaluateScript()).not.toThrow();
    const [section] = appBlocks();

    expect(() => setFilter("очередь")).not.toThrow();
    expect(section.hidden).toBe(false);
    expect(section.open).toBe(true);
    setFilter("");
    expect(section.open).toBe(false);

    expect(() => setFilter("новая")).not.toThrow();
    expect(section.hidden).toBe(false);
    expect(requiredElement<HTMLElement>("[data-hoocon-perm-item]", section).hidden).toBe(false);
  });
});
