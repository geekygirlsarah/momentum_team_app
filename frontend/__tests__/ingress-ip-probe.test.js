import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { JSDOM } from "jsdom";
import { describe, expect, it, vi } from "vitest";

const script = readFileSync(
  resolve("programs", "static", "js", "ingress_ip_probe.js"),
  "utf8",
);

function setup(fetch) {
  const dom = new JSDOM(
    `<form id="ingress-ip-probe" action="/probe/" data-test-ip="203.0.113.42">
      <input name="csrfmiddlewaretoken" value="csrf-value">
      <input name="expected_ip" value="8.8.8.8">
      <button type="submit">Run</button>
    </form>
    <div id="probe-results"></div>`,
    { url: "https://momentumteam.app/probe/", runScripts: "outside-only" },
  );
  dom.window.fetch = fetch;
  dom.window.eval(script);
  dom.window.document.dispatchEvent(new dom.window.Event("DOMContentLoaded"));
  const form = dom.window.document.getElementById("ingress-ip-probe");
  return { dom, form };
}

async function submit(form, dom) {
  form.dispatchEvent(new dom.window.Event("submit", { bubbles: true, cancelable: true }));
  await new Promise((resolve) => setTimeout(resolve, 0));
}

describe("ingress IP probe", () => {
  it("compares normal and forged requests without displaying the expected IP", async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce({ ok: true, json: async () => ({ result: "matches_expected" }) })
      .mockResolvedValueOnce({ ok: true, json: async () => ({ result: "matches_test_value" }) });
    const { dom, form } = setup(fetch);
    await submit(form, dom);

    expect(fetch).toHaveBeenCalledTimes(2);
    expect(fetch.mock.calls[0][1].headers).toEqual({ "X-CSRFToken": "csrf-value" });
    expect(fetch.mock.calls[1][1].headers).toEqual({
      "X-CSRFToken": "csrf-value",
      "CF-Connecting-IP": "203.0.113.42",
    });
    expect(fetch.mock.calls[1][1].body.get("expected_ip")).toBe("8.8.8.8");
    const text = dom.window.document.getElementById("probe-results").textContent;
    expect(text).toContain("Django received the expected address.");
    expect(text).toContain("Django received the forged test address.");
    expect(text).not.toContain("8.8.8.8");
    expect(form.querySelector("button").disabled).toBe(false);
    dom.window.close();
  });

  it("reports blocked requests as inconclusive", async () => {
    const fetch = vi.fn()
      .mockResolvedValueOnce({ ok: true, json: async () => ({ result: "matches_expected" }) })
      .mockResolvedValueOnce({ ok: false, status: 403 });
    const { dom, form } = setup(fetch);
    await submit(form, dom);
    expect(dom.window.document.getElementById("probe-results").textContent)
      .toContain("HTTP 403");
    expect(dom.window.document.getElementById("probe-results").textContent)
      .toContain("investigate the cause");
    dom.window.close();
  });

  it("reports invalid input without echoing the submitted address", async () => {
    const fetch = vi.fn().mockResolvedValue({
      ok: false,
      status: 400,
      json: async () => ({ error: "Enter a valid public IP address." }),
    });
    const { dom, form } = setup(fetch);
    await submit(form, dom);
    const text = dom.window.document.getElementById("probe-results").textContent;
    expect(text).toContain("Enter a valid public IP address.");
    expect(text).not.toContain("8.8.8.8");
    dom.window.close();
  });
});
