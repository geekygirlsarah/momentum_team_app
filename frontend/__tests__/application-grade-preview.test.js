import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { JSDOM } from "jsdom";
import { afterEach, describe, expect, it } from "vitest";

const template = readFileSync(
  resolve("templates", "applications", "step5_student_info.html"),
  "utf8",
);
const script = template
  .match(/<script\b[^>]*nonce=[^>]*>([\s\S]*?)<\/script>/)[1]
  .replace("{{ academic_year_ending|default:0 }}", "2027");

let dom;

function initialize(grade) {
  dom = new JSDOM(
    `<select id="id_school_name"><option value="">School</option></select>
     <select id="id_grade">
       <option value="">Select a grade</option>
       <option value="0">Kindergarten</option>
       <option value="9">9th grade</option>
       <option value="12">12th grade</option>
     </select>
     <input id="id_graduation_year" type="hidden" disabled>
     <div id="grad-year-display"></div>`,
    { runScripts: "outside-only" },
  );
  dom.window.TomSelect = class {
    on() {}
  };
  const select = dom.window.document.getElementById("id_grade");
  select.value = grade;
  dom.window.eval(script);
  dom.window.document.dispatchEvent(new dom.window.Event("DOMContentLoaded"));
  return select;
}

function preview() {
  return dom.window.document.getElementById("grad-year-display").textContent;
}

describe("application graduation year preview", () => {
  afterEach(() => {
    dom.window.close();
  });

  it("shows the graduation year for a prefilled grade", () => {
    initialize("9");

    expect(preview()).toBe("Expected graduation year: 2030");
  });

  it("updates the preview when the grade changes, including kindergarten", () => {
    const select = initialize("");
    expect(preview()).toBe("");

    select.value = "12";
    select.dispatchEvent(new dom.window.Event("change"));
    expect(preview()).toBe("Expected graduation year: 2027");

    select.value = "0";
    select.dispatchEvent(new dom.window.Event("change"));
    expect(preview()).toBe("Expected graduation year: 2039");
  });

  it("clears the preview when the grade is cleared", () => {
    const select = initialize("9");
    select.value = "";
    select.dispatchEvent(new dom.window.Event("change"));

    expect(preview()).toBe("");
  });
});
