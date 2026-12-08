// Clear browser-side HTMX history before returning to the sign-in page.

try {
  for (let index = localStorage.length - 1; index >= 0; index -= 1) {
    const key = localStorage.key(index);
    if (key && key.startsWith("htmx-history")) {
      localStorage.removeItem(key);
    }
  }
} catch (_error) {
  // Storage can be disabled by browser policy; the server session is already cleared.
}

const redirect = document.currentScript?.dataset.redirect || "/login";
window.location.replace(redirect);
