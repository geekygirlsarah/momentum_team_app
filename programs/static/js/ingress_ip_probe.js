document.addEventListener("DOMContentLoaded", () => {
  const form = document.getElementById("ingress-ip-probe");
  if (!form) return;

  const results = document.getElementById("probe-results");
  const button = form.querySelector('button[type="submit"]');
  const descriptions = {
    matches_expected: "Django received the expected address.",
    matches_test_value: "Django received the forged test address.",
    different: "Django received a different address.",
    missing_or_invalid: "The header was missing or invalid at Django.",
  };

  async function check(expected, csrf, forged) {
    const headers = { "X-CSRFToken": csrf };
    if (forged) headers["CF-Connecting-IP"] = form.dataset.testIp;
    const response = await fetch(form.action || window.location.href, {
      method: "POST",
      credentials: "same-origin",
      cache: "no-store",
      headers,
      body: new URLSearchParams({ expected_ip: expected }),
    });
    if (!response.ok) {
      if (response.status === 400) {
        const data = await response.json();
        return data.error || "Invalid input; check the expected IP address.";
      }
      return `Request was rejected or failed (HTTP ${response.status}); investigate the cause.`;
    }
    const data = await response.json();
    return descriptions[data.result] || "Unexpected response; investigate the cause.";
  }

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const expected = form.elements.expected_ip.value.trim();
    const csrf = form.elements.csrfmiddlewaretoken.value;
    results.textContent = "Running checks...";
    button.disabled = true;
    try {
      const baseline = await check(expected, csrf, false);
      const forged = await check(expected, csrf, true);
      results.textContent = `Normal request: ${baseline} Forged-header request: ${forged}`;
    } catch (error) {
      results.textContent = "A request failed before a comparison could be returned.";
    } finally {
      button.disabled = false;
    }
  });
});
