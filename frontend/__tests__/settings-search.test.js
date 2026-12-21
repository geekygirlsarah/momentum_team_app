import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { JSDOM } from "jsdom";
import { describe, expect, it } from "vitest";

const settingsSearchScript = readFileSync(
  resolve("programs", "static", "js", "settings_search.js"),
  "utf8",
);

function initialize() {
  const dom = new JSDOM(`
    <div data-settings-search-wrapper hidden>
      <label for="settingsSearch">Search settings</label>
      <input id="settingsSearch" type="search" aria-controls="settingsTabs">
    </div>
    <nav id="settingsTabs">
      <div data-settings-group-heading="1">People &amp; Access</div>
      <a href="?tab=teams" data-settings-search-item data-settings-label="Teams" data-settings-keywords="team roster" data-settings-group="1">Teams</a>
      <a href="?tab=permissions" data-settings-search-item data-settings-label="Permissions" data-settings-keywords="roles access" data-settings-group="1">Permissions</a>
      <div data-settings-group-heading="2">Organization</div>
      <a href="?tab=org_accounts" data-settings-search-item data-settings-label="Org Accounts" data-settings-keywords="username login" data-settings-group="2">Org Accounts</a>
    </nav>
    <p id="settingsSearchEmpty" role="status" hidden>No settings match</p>
  `, { runScripts: "outside-only" });
  dom.window.eval(settingsSearchScript);
  dom.window.document.dispatchEvent(
    new dom.window.Event("DOMContentLoaded"),
  );
  return dom;
}

function input(dom, value) {
  const search = dom.window.document.getElementById("settingsSearch");
  search.value = value;
  search.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  return search;
}

function keydown(dom, key) {
  const search = dom.window.document.getElementById("settingsSearch");
  const event = new dom.window.KeyboardEvent("keydown", {
    key,
    bubbles: true,
    cancelable: true,
  });
  search.dispatchEvent(event);
  return event;
}

function items(dom) {
  return Array.from(
    dom.window.document.querySelectorAll("[data-settings-search-item]"),
  );
}

describe("settings rail search", () => {
  it("matches section labels case-insensitively", () => {
    const dom = initialize();
    input(dom, "pErM");

    expect(items(dom).map((item) => item.hidden)).toEqual([
      true,
      false,
      true,
    ]);
  });

  it("matches optional keywords", () => {
    const dom = initialize();
    input(dom, "LOGIN");

    expect(items(dom).map((item) => item.hidden)).toEqual([
      true,
      true,
      false,
    ]);
  });

  it("hides empty group headings and shows the no-match message", () => {
    const dom = initialize();
    input(dom, "no such setting");

    expect(items(dom).every((item) => item.hidden)).toBe(true);
    expect(
      Array.from(
        dom.window.document.querySelectorAll("[data-settings-group-heading]"),
      ).every((heading) => heading.hidden),
    ).toBe(true);
    expect(dom.window.document.getElementById("settingsSearchEmpty").hidden).toBe(
      false,
    );
  });

  it("keeps a group heading visible while that group has a match", () => {
    const dom = initialize();
    input(dom, "team");
    const headings = dom.window.document.querySelectorAll(
      "[data-settings-group-heading]",
    );

    expect(headings[0].hidden).toBe(false);
    expect(headings[1].hidden).toBe(true);
  });

  it("clears the filter and restores the rail on Escape", () => {
    const dom = initialize();
    const search = input(dom, "no such setting");
    const event = keydown(dom, "Escape");

    expect(event.defaultPrevented).toBe(true);
    expect(search.value).toBe("");
    expect(items(dom).every((item) => !item.hidden)).toBe(true);
    expect(
      Array.from(
        dom.window.document.querySelectorAll("[data-settings-group-heading]"),
      ).every((heading) => !heading.hidden),
    ).toBe(true);
    expect(dom.window.document.getElementById("settingsSearchEmpty").hidden).toBe(
      true,
    );
  });

  it("opens the first visible match on Enter", () => {
    const dom = initialize();
    input(dom, "e");
    const allItems = items(dom);
    const clicked = [];
    allItems.forEach((item, index) => {
      item.addEventListener("click", (event) => {
        event.preventDefault();
        clicked.push(index);
      });
    });

    const event = keydown(dom, "Enter");

    expect(event.defaultPrevented).toBe(true);
    expect(clicked).toEqual([0]);
  });

  it("does not navigate on Enter when the query is empty", () => {
    const dom = initialize();
    const clicked = [];
    items(dom).forEach((item, index) => {
      item.addEventListener("click", () => clicked.push(index));
    });

    keydown(dom, "Enter");

    expect(clicked).toEqual([]);
  });
});