import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { JSDOM } from "jsdom";
import { describe, expect, it, vi } from "vitest";

const script = readFileSync(
  resolve("programs", "static", "js", "portal_address_support.js"),
  "utf8",
);

function initialize() {
  const dom = new JSDOM(`
    <a id="portalAddressSupport" href="#helpPane">Contact Momentum support</a>
    <select id="helpTicketType">
      <option value="team">Team support</option>
      <option value="portal">Portal support</option>
    </select>
    <textarea id="helpQuestion"></textarea>
  `, { runScripts: "outside-only" });
  dom.window.confirm = vi.fn();
  dom.window.eval(script);
  dom.window.document.dispatchEvent(new dom.window.Event("DOMContentLoaded"));
  return dom;
}

function click(dom) {
  const link = dom.window.document.getElementById("portalAddressSupport");
  link.addEventListener("click", (event) => event.preventDefault());
  link.click();
}

describe("portal address support", () => {
  it("selects portal support and provides an editable domain setup draft", () => {
    const dom = initialize();
    click(dom);

    expect(dom.window.document.getElementById("helpTicketType").value).toBe("portal");
    expect(dom.window.document.getElementById("helpQuestion").value).toContain("CNAME");
    expect(dom.window.document.getElementById("helpQuestion").value).toContain("hostname");
  });

  it("preserves an existing portal support draft", () => {
    const dom = initialize();
    const type = dom.window.document.getElementById("helpTicketType");
    const question = dom.window.document.getElementById("helpQuestion");
    type.value = "portal";
    question.value = "My existing draft";
    click(dom);

    expect(question.value).toBe("My existing draft");
    expect(type.value).toBe("portal");
    expect(dom.window.confirm).not.toHaveBeenCalled();
  });

  it.each([true, false])(
    "asks before switching a team draft's recipient (confirmation: %s)",
    (confirmed) => {
      const dom = initialize();
      const type = dom.window.document.getElementById("helpTicketType");
      const question = dom.window.document.getElementById("helpQuestion");
      question.value = "My team draft";
      dom.window.confirm.mockReturnValue(confirmed);
      click(dom);

      expect(dom.window.confirm).toHaveBeenCalledOnce();
      expect(type.value).toBe(confirmed ? "portal" : "team");
      expect(question.value).toBe("My team draft");
    },
  );
});
