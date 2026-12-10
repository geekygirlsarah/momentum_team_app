(function () {
  const collator = new Intl.Collator(undefined, {
    numeric: true,
    sensitivity: "base",
  });

  function compareNames(left, right) {
    return (
      collator.compare(left.dataset.sortName || "", right.dataset.sortName || "") ||
      collator.compare(left.id, right.id)
    );
  }

  function compareDepartures(left, right) {
    const leftUnassigned = left.dataset.departure === "none";
    const rightUnassigned = right.dataset.departure === "none";
    if (leftUnassigned !== rightUnassigned) {
      return leftUnassigned ? 1 : -1;
    }

    return (
      collator.compare(
        left.dataset.sortDepartureDate || "",
        right.dataset.sortDepartureDate || "",
      ) ||
      collator.compare(
        left.dataset.sortDepartureTime || "",
        right.dataset.sortDepartureTime || "",
      ) ||
      collator.compare(
        left.dataset.sortDepartureLabel || "",
        right.dataset.sortDepartureLabel || "",
      ) ||
      compareNames(left, right)
    );
  }

  function comparePayments(left, right) {
    const rankDifference =
      Number(left.dataset.paymentRank) - Number(right.dataset.paymentRank);
    if (rankDifference) {
      return rankDifference;
    }

    if (Number(left.dataset.paymentRank) === 0) {
      const balanceDifference =
        Number(right.dataset.paymentBalance) - Number(left.dataset.paymentBalance);
      if (balanceDifference) {
        return balanceDifference;
      }
    }

    return compareNames(left, right);
  }

  function sortStatusGroup(group, sortBy) {
    const list = group.querySelector(".student-signup-list");
    if (!list) {
      return;
    }

    const rows = Array.from(list.querySelectorAll("tr[id^='travel-signup-']"));
    rows.sort((left, right) => {
      if (sortBy === "departure") {
        return compareDepartures(left, right);
      }
      if (sortBy === "payment") {
        return comparePayments(left, right);
      }
      return compareNames(left, right);
    });
    rows.forEach((row) => list.appendChild(row));
  }

  function initializeRosterSort() {
    document.querySelectorAll("[data-student-signup-sort]").forEach((select) => {
      const roster = select.closest(".card");
      if (!roster) {
        return;
      }

      const sortRoster = () => {
        roster.querySelectorAll(".student-signup-status-group").forEach((group) => {
          sortStatusGroup(group, select.value);
        });
      };

      select.addEventListener("change", sortRoster);
      sortRoster();
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initializeRosterSort);
  } else {
    initializeRosterSort();
  }
})();