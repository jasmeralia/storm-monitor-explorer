"use strict";

document.addEventListener("htmx:configRequest", (event) => {
  event.detail.headers["X-Requested-With"] = "XMLHttpRequest";
});

document.addEventListener("click", async (event) => {
  if (event.target instanceof HTMLElement && event.target.matches("[data-copy-link]")) {
    await navigator.clipboard.writeText(window.location.href);
    event.target.textContent = "Link copied";
  }
});
