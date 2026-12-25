(function () {
  function initializePortalAddressSupport() {
    const link = document.getElementById("portalAddressSupport");
    const type = document.getElementById("helpTicketType");
    const question = document.getElementById("helpQuestion");
    if (!link || !type || !question) {
      return;
    }

    link.addEventListener("click", () => {
      if (question.value.trim()) {
        if (
          type.value !== "portal" &&
          !window.confirm(
            "You have an unsent team support draft. Switch its recipient to portal support?",
          )
        ) {
          return;
        }
      } else {
        question.value =
          "I'd like to connect a custom portal address.\n\n" +
          "Hostname: [enter your hostname]\n\n" +
          "Please provide the CNAME target and help with activation.";
      }
      type.value = "portal";
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initializePortalAddressSupport);
  } else {
    initializePortalAddressSupport();
  }
})();
