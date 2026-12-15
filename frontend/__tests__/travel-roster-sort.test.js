import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { JSDOM } from "jsdom";
import { describe, expect, it } from "vitest";

const travelRosterSortScript = readFileSync(
  resolve("programs", "static", "js", "travel_roster_sort.js"),
  "utf8",
);

const signupRow = (id, name, attributes = {}) => `
  <tr id="travel-signup-${id}" data-sort-name="${name}"
    data-departure="${attributes.departure ?? "none"}"
    data-sort-departure-date="${attributes.date ?? ""}"
    data-sort-departure-time="${attributes.time ?? ""}"
    data-sort-departure-label="${attributes.label ?? ""}"
    ${attributes.paymentRank === undefined ? "" : `data-payment-rank="${attributes.paymentRank}" data-payment-balance="${attributes.balance ?? 0}"`}>
    <td>${name}</td>
  </tr>
`;

function initialize(html) {
  const dom = new JSDOM(html, { runScripts: "outside-only" });
  dom.window.eval(travelRosterSortScript);
  dom.window.document.dispatchEvent(new dom.window.Event("DOMContentLoaded"));
  return dom;
}

function sortedIds(dom, status) {
  return Array.from(
    dom.window.document.querySelector(`[data-status="${status}"] tbody`).rows,
    (row) => row.id,
  );
}

function changeSort(dom, sortBy) {
  const select = dom.window.document.querySelector("[data-student-signup-sort]");
  select.value = sortBy;
  select.dispatchEvent(new dom.window.Event("change"));
}

describe("travel roster sorting", () => {
  it("sorts names within each status group by default without moving edit dialogs", () => {
    const dom = initialize(`
      <section class="card">
        <select data-student-signup-sort>
          <option value="name" selected>Name</option>
          <option value="departure">Departure</option>
          <option value="payment">Payment</option>
        </select>
        <div class="student-signup-status-group" data-status="approved">
          <table><tbody class="student-signup-list">
            ${signupRow(1, "Zoe")}${signupRow(2, "Amy")}
          </tbody></table>
        </div>
        <div class="student-signup-status-group" data-status="interested">
          <table><tbody class="student-signup-list">
            ${signupRow(3, "Bri")}${signupRow(4, "Ari")}
          </tbody></table>
        </div>
      </section>
      <div id="signup-edit-modal-1"></div>
    `);

    expect(sortedIds(dom, "approved")).toEqual([
      "travel-signup-2",
      "travel-signup-1",
    ]);
    expect(sortedIds(dom, "interested")).toEqual([
      "travel-signup-4",
      "travel-signup-3",
    ]);
    expect(dom.window.document.getElementById("signup-edit-modal-1")).not.toBeNull();
  });

  it("sorts departures chronologically and leaves unassigned students last", () => {
    const dom = initialize(`
      <section class="card">
        <select data-student-signup-sort>
          <option value="name" selected>Name</option>
          <option value="departure">Departure</option>
        </select>
        <div class="student-signup-status-group" data-status="approved">
          <table><tbody class="student-signup-list">
            ${signupRow(1, "Later", { departure: "1", date: "2027-01-03" })}
            ${signupRow(2, "Unassigned")}
            ${signupRow(3, "Earlier", { departure: "2", date: "2027-01-01" })}
          </tbody></table>
        </div>
      </section>
    `);
    changeSort(dom, "departure");

    expect(sortedIds(dom, "approved")).toEqual([
      "travel-signup-3",
      "travel-signup-1",
      "travel-signup-2",
    ]);
  });

  it("puts balances due first, highest balance first, then paid and unavailable", () => {
    const dom = initialize(`
      <section class="card">
        <select data-student-signup-sort>
          <option value="name" selected>Name</option>
          <option value="payment">Payment</option>
        </select>
        <div class="student-signup-status-group" data-status="approved">
          <table><tbody class="student-signup-list">
            ${signupRow(1, "Paid", { paymentRank: 1 })}
            ${signupRow(2, "Small balance", { paymentRank: 0, balance: 5 })}
            ${signupRow(3, "Unavailable", { paymentRank: 2 })}
            ${signupRow(4, "Large balance", { paymentRank: 0, balance: 20 })}
          </tbody></table>
        </div>
      </section>
    `);
    changeSort(dom, "payment");

    expect(sortedIds(dom, "approved")).toEqual([
      "travel-signup-4",
      "travel-signup-2",
      "travel-signup-1",
      "travel-signup-3",
    ]);
  });
});