(function () {
  function initializeSettingsSearch() {
    const wrapper = document.querySelector("[data-settings-search-wrapper]");
    const input = document.getElementById("settingsSearch");
    const navigation = document.getElementById("settingsTabs");
    const emptyMessage = document.getElementById("settingsSearchEmpty");

    if (!wrapper || !input || !navigation || !emptyMessage) {
      return;
    }

    const items = Array.from(
      navigation.querySelectorAll("[data-settings-search-item]"),
    );
    const headings = Array.from(
      navigation.querySelectorAll("[data-settings-group-heading]"),
    );

    function updateFilter() {
      const query = input.value.trim().toLowerCase();
      let visibleCount = 0;

      items.forEach((item) => {
        const label = item.dataset.settingsLabel || "";
        const keywords = item.dataset.settingsKeywords || "";
        const matches = `${label} ${keywords}`.toLowerCase().includes(query);
        item.hidden = !matches;
        if (matches) {
          visibleCount += 1;
        }
      });

      headings.forEach((heading) => {
        const group = heading.dataset.settingsGroupHeading;
        heading.hidden = !items.some(
          (item) =>
            item.dataset.settingsGroup === group && !item.hidden,
        );
      });

      emptyMessage.hidden = visibleCount > 0;
    }

    wrapper.hidden = false;
    input.addEventListener("input", updateFilter);
    input.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && input.value) {
        event.preventDefault();
        input.value = "";
        updateFilter();
        return;
      }

      if (event.key === "Enter") {
        event.preventDefault();
        if (event.isComposing || !input.value.trim()) {
          return;
        }

        const firstMatch = items.find((item) => !item.hidden);
        if (firstMatch) {
          firstMatch.click();
        }
      }
    });

    updateFilter();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initializeSettingsSearch);
  } else {
    initializeSettingsSearch();
  }
})();