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

function setRowFontSize(value, save) {
  const size = Math.max(11, Math.min(16, Number(value) || 13));
  document.documentElement.style.setProperty("--row-font", `${size}px`);
  const slider = document.querySelector("[data-row-font-size]");
  if (slider) slider.value = String(size);
  if (save) {
    try {
      localStorage.setItem("wishlist-row-font-size", String(size));
    } catch (_error) {
      // Keep the current page usable when storage is unavailable.
    }
  }
}

document.addEventListener("input", (event) => {
  if (event.target instanceof HTMLInputElement && event.target.matches("[data-row-font-size]")) {
    setRowFontSize(event.target.value, true);
  }
});

document.addEventListener("click", (event) => {
  if (!(event.target instanceof HTMLElement)) return;
  const closeButton = event.target.closest("[data-close-detail]");
  if (closeButton) {
    const detailRow = closeButton.closest("tr.wishlist-detail-row");
    if (detailRow instanceof HTMLTableRowElement) detailRow.hidden = true;
    return;
  }
  const detailsLink = event.target.closest(".icon-button");
  if (detailsLink) {
    const detailRow = detailsLink.closest("tr")?.nextElementSibling;
    if (detailRow instanceof HTMLTableRowElement) detailRow.hidden = false;
  }
});

try {
  setRowFontSize(localStorage.getItem("wishlist-row-font-size") || 13, false);
} catch (_error) {
  setRowFontSize(13, false);
}

document.addEventListener("htmx:load", () => {
  try {
    setRowFontSize(localStorage.getItem("wishlist-row-font-size") || 13, false);
  } catch (_error) {
    setRowFontSize(13, false);
  }
});

function chartPoints(chart) {
  return Array.from(chart.querySelectorAll("[data-point-index]"));
}

function showChartPoint(chart, point) {
  if (!point) return;
  const svg = chart.querySelector("svg");
  const tooltip = chart.querySelector(".price-chart-tooltip");
  const guide = chart.querySelector(".price-chart-guide");
  const rect = svg.getBoundingClientRect();
  const scaleX = rect.width / 640;
  const scaleY = rect.height / 280;
  const x = Number(point.dataset.pointX);
  const y = Number(point.dataset.pointY);
  guide.setAttribute("x1", String(x));
  guide.setAttribute("x2", String(x));
  guide.setAttribute("y1", "16");
  guide.setAttribute("y2", "212");
  guide.style.opacity = "1";
  tooltip.textContent = `${point.dataset.pointDate} · ${point.dataset.pointPrice}`;
  tooltip.hidden = false;
  tooltip.style.left = `${Math.min(rect.width - tooltip.offsetWidth, x * scaleX)}px`;
  tooltip.style.top = `${Math.max(0, y * scaleY - tooltip.offsetHeight - 6)}px`;
  chart.dataset.activePoint = point.dataset.pointIndex;
}

function closePriceCharts() {
  document.querySelectorAll("[data-price-chart]").forEach((chart) => {
    const tooltip = chart.querySelector(".price-chart-tooltip");
    const guide = chart.querySelector(".price-chart-guide");
    tooltip.hidden = true;
    guide.style.opacity = "0";
    delete chart.dataset.activePoint;
  });
}

function inspectPriceChart(event) {
  const chart = event.target.closest?.("[data-price-chart]");
  if (!chart || !event.isPrimary) return;
  const svg = chart.querySelector("svg");
  const rect = svg.getBoundingClientRect();
  const targetX = (event.clientX - rect.left) / rect.width * 640;
  const nearest = chartPoints(chart).reduce((best, point) =>
    Math.abs(Number(point.dataset.pointX) - targetX) < Math.abs(Number(best.dataset.pointX) - targetX)
      ? point : best
  );
  showChartPoint(chart, nearest);
}

document.addEventListener("pointermove", inspectPriceChart);
document.addEventListener("pointerdown", inspectPriceChart);

document.addEventListener("keydown", (event) => {
  if (event.key === "Escape") {
    closePriceCharts();
    return;
  }
  if (!event.target.matches?.("[data-price-chart] svg")) return;
  if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown"].includes(event.key)) return;
  event.preventDefault();
  const chart = event.target.closest("[data-price-chart]");
  const points = chartPoints(chart);
  const active = Number(chart.dataset.activePoint || 0);
  const direction = event.key === "ArrowLeft" || event.key === "ArrowDown" ? -1 : 1;
  const next = Math.max(0, Math.min(points.length - 1, active + direction));
  showChartPoint(chart, points[next]);
});

document.addEventListener("click", (event) => {
  if (!event.target.closest?.("[data-price-chart]")) closePriceCharts();
});
