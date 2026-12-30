import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { JSDOM } from "jsdom";
import { describe, expect, it } from "vitest";

const template = readFileSync(
  resolve("templates", "marketing", "landing.html"),
  "utf8",
);
const script = template.match(/<script\b[^>]*>([\s\S]*?)<\/script>/)[1];

describe("team directory search", () => {
  it("finds a team's subdomain even when it uses a custom portal domain", () => {
    const dom = new JSDOM(`
      <input id="teamSearchInput">
      <div id="teamListContainer">
        <a id="matchingTeam" class="team-item d-flex"
           data-team-name="steel city robotics"
           data-team-subdomain="scr"
           data-team-domain="robotics.example.test">Steel City Robotics</a>
        <a id="otherTeam" class="team-item d-flex"
           data-team-name="other team"
           data-team-subdomain="other"
           data-team-domain="other.momentumteam.app">Other Team</a>
      </div>
      <p id="noTeamsFound" class="d-none">No teams found</p>
    `, { runScripts: "outside-only" });
    dom.window.eval(script);
    dom.window.document.dispatchEvent(new dom.window.Event("DOMContentLoaded"));
    const search = dom.window.document.getElementById("teamSearchInput");
    search.value = " SCR ";
    search.dispatchEvent(new dom.window.Event("input"));

    expect(dom.window.document.getElementById("matchingTeam").classList.contains("d-none")).toBe(false);
    expect(dom.window.document.getElementById("otherTeam").classList.contains("d-none")).toBe(true);
    expect(dom.window.document.getElementById("noTeamsFound").classList.contains("d-none")).toBe(true);
    dom.window.close();
  });
});
