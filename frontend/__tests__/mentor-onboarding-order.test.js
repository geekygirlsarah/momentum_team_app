import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { JSDOM } from "jsdom";
import { describe, expect, it } from "vitest";

const onboardingOrderScript = readFileSync(
  resolve("programs", "static", "js", "mentor_onboarding_order.js"),
  "utf8",
);

function step(id, title, displayOrder) {
  return `
    <div data-mentor-onboarding-step>
      <input name="step-${id}-title" value="${title}">
      <input name="step-${id}-description" value="Description ${title}">
      <input name="step-${id}-mentor_can_complete" type="checkbox" checked>
      <span data-onboarding-step-number>${displayOrder}.</span>
      <button type="button" data-onboarding-move="up">Move up</button>
      <button type="button" data-onboarding-move="down">Move down</button>
    </div>
  `;
}

function initialize() {
  const dom = new JSDOM(
    `<form><div data-mentor-onboarding-step-list data-start-number="3">
      ${step(1, "First", 10)}${step(2, "Second", 20)}${step(3, "Third", 30)}
    </div></form>`,
    { runScripts: "outside-only" },
  );
  dom.window.eval(onboardingOrderScript);
  dom.window.document.dispatchEvent(new dom.window.Event("DOMContentLoaded"));
  return dom;
}

function rows(dom) {
  return Array.from(
    dom.window.document.querySelectorAll("[data-mentor-onboarding-step]"),
  );
}

describe("mentor onboarding step ordering", () => {
  it("moves a step, updates its number, and preserves its other values", () => {
    const dom = initialize();
    const allRows = rows(dom);
    const secondRow = allRows[1];

    expect(allRows[0].querySelector('[data-onboarding-move="up"]').disabled).toBe(
      true,
    );
    secondRow
      .querySelector('[data-onboarding-move="up"]')
      .dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));

    expect(rows(dom).map((row) => row.querySelector('[name$="-title"]').value)).toEqual([
      "Second",
      "First",
      "Third",
    ]);
    expect(rows(dom).map((row) => row.querySelector("[data-onboarding-step-number]").textContent)).toEqual([
      "4.",
      "5.",
      "6.",
    ]);
    expect(rows(dom)[0].querySelector('[name$="-description"]').value).toBe(
      "Description Second",
    );
    expect(rows(dom)[0].querySelector('[name$="-mentor_can_complete"]').checked).toBe(
      true,
    );
    expect(rows(dom)[0].querySelector('[data-onboarding-move="up"]').disabled).toBe(
      true,
    );
    expect(rows(dom)[2].querySelector('[data-onboarding-move="down"]').disabled).toBe(
      true,
    );
  });

  it("does not move the first or last step past the list boundary", () => {
    const dom = initialize();
    const allRows = rows(dom);

    expect(allRows[0].querySelector('[data-onboarding-move="up"]').disabled).toBe(
      true,
    );
    expect(allRows[2].querySelector('[data-onboarding-move="down"]').disabled).toBe(
      true,
    );
    allRows[2]
      .querySelector('[data-onboarding-move="down"]')
      .dispatchEvent(new dom.window.MouseEvent("click", { bubbles: true }));

    expect(rows(dom).map((row) => row.querySelector('[name$="-title"]').value)).toEqual([
      "First",
      "Second",
      "Third",
    ]);
  });
});