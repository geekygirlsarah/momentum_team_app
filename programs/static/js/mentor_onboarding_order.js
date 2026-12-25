(function () {
  function getSteps(list) {
    return Array.from(list.querySelectorAll("[data-mentor-onboarding-step]"));
  }

  function updateMoveButtons(list) {
    const steps = getSteps(list);
    steps.forEach((step, index) => {
      const upButton = step.querySelector('[data-onboarding-move="up"]');
      const downButton = step.querySelector('[data-onboarding-move="down"]');
      if (upButton) {
        upButton.hidden = false;
        upButton.disabled = index === 0;
      }
      if (downButton) {
        downButton.hidden = false;
        downButton.disabled = index === steps.length - 1;
      }
    });
  }

  function updateStepNumbers(list) {
    const startNumber = Number(list.dataset.startNumber) || 0;
    getSteps(list).forEach((step, index) => {
      const number = step.querySelector("[data-onboarding-step-number]");
      if (number) {
        number.textContent = `${startNumber + index + 1}.`;
      }
    });
  }

  function initializeStepLists() {
    document.querySelectorAll("[data-mentor-onboarding-step-list]").forEach((list) => {
      updateStepNumbers(list);
      updateMoveButtons(list);
    });

    document.addEventListener("click", (event) => {
      const button = event.target.closest("[data-onboarding-move]");
      if (!button || button.disabled) {
        return;
      }

      const step = button.closest("[data-mentor-onboarding-step]");
      const list = button.closest("[data-mentor-onboarding-step-list]");
      if (!step || !list) {
        return;
      }

      const steps = getSteps(list);
      const index = steps.indexOf(step);
      const direction = button.dataset.onboardingMove;
      const neighbor = direction === "up" ? steps[index - 1] : steps[index + 1];
      if (!neighbor) {
        return;
      }

      if (direction === "up") {
        list.insertBefore(step, neighbor);
      } else {
        list.insertBefore(neighbor, step);
      }

      updateStepNumbers(list);
      updateMoveButtons(list);
    });
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initializeStepLists);
  } else {
    initializeStepLists();
  }
})();