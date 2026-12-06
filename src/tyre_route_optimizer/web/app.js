"use strict";

const ROUTE_COLORS = [
  "#2f6bff", "#f97316", "#10b981", "#a855f7", "#ef4444", "#0ea5e9",
  "#d97706", "#ec4899", "#14b8a6", "#6366f1", "#65a30d", "#e11d48",
];
const FIELDS = ["depot_name", "depot_address", "max_days", "max_minutes", "buffer_minutes", "search_seconds", "start_time"];
const STORAGE_KEY = "tyre-route-optimizer:form";
const STEPS = [
  { label: "Reading the spreadsheet", match: /^Reading/ },
  { label: "Locating addresses", match: /^Locating/ },
  { label: "Fetching driving times", match: /^Retrieving/ },
  { label: "Optimising the routes", match: /^Finding/ },
  { label: "Drawing the routes", match: /^Drawing/ },
];
const MAPS_JS_CONSOLE = "https://console.cloud.google.com/apis/library/maps-backend.googleapis.com";
// Space kept around routes when the map zooms to them; enough for the stop pins.
const FIT_PADDING = 40;
const ICONS = {
  home: '<path d="M3 11 12 4l9 7"/><path d="M5.5 9.5V19a1 1 0 0 0 1 1H10v-5.5h4V20h3.5a1 1 0 0 0 1-1V9.5"/>',
  pin: '<path d="M12 21s7-6.2 7-11.5A7 7 0 0 0 5 9.5C5 14.8 12 21 12 21z"/><circle cx="12" cy="9.5" r="2.5"/>',
  target: '<circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="2.2"/><path d="M12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3"/>',
  alert: '<circle cx="12" cy="12" r="9"/><path d="M12 7.5v5.5"/><path d="M12 16.5h.01"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5.5"/><path d="M12 7.5h.01"/>',
};

const state = {
  config: null,
  file: null,
  plan: null,
  focusDay: null,
  hoverDay: null,
  map: null,
  mapsFailure: null,
  mapsError: "",
  busy: false,
};
let mapsLoader = null;

const $ = (selector) => document.querySelector(selector);
const SVG_NS = "http://www.w3.org/2000/svg";

/* DOM helpers: text always goes through text nodes, never through HTML. */

function setProps(node, props) {
  for (const [key, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (key === "vars") {
      for (const [name, v] of Object.entries(value)) node.style.setProperty(`--${name}`, v);
    } else if (key === "dataset") {
      Object.assign(node.dataset, value);
    } else if (key.startsWith("on") && typeof value === "function") {
      node.addEventListener(key.slice(2), value);
    } else {
      node.setAttribute(key, value === true ? "" : String(value));
    }
  }
}

function append(node, children) {
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function h(tag, props, ...children) {
  const node = document.createElement(tag);
  setProps(node, props);
  return append(node, children);
}

function svg(tag, props, ...children) {
  const node = document.createElementNS(SVG_NS, tag);
  setProps(node, props);
  return append(node, children);
}

function icon(name, className = "icon") {
  const node = svg("svg", {
    class: className, viewBox: "0 0 24 24", fill: "none", stroke: "currentColor",
    "stroke-width": "1.9", "stroke-linecap": "round", "stroke-linejoin": "round", "aria-hidden": "true",
  });
  node.innerHTML = ICONS[name]; // Constant markup defined above.
  return node;
}

/* Formatting */

const plural = (count, word) => `${count} ${word}${count === 1 ? "" : "s"}`;
const routeColor = (index) => ROUTE_COLORS[index % ROUTE_COLORS.length];

function formatDuration(seconds) {
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  const rest = minutes % 60;
  return rest ? `${Math.floor(minutes / 60)} h ${String(rest).padStart(2, "0")} min` : `${minutes / 60} h`;
}

function startSeconds() {
  const match = /^(\d{1,2}):(\d{2})/.exec($("#start_time").value || "");
  return match ? Number(match[1]) * 3600 + Number(match[2]) * 60 : 8 * 3600;
}

function formatClock(offset) {
  const total = startSeconds() + offset;
  const days = Math.floor(total / 86400);
  const inDay = total - days * 86400;
  const text = `${String(Math.floor(inDay / 3600)).padStart(2, "0")}:${String(Math.floor((inDay % 3600) / 60)).padStart(2, "0")}`;
  return days > 0 ? `${text} +${days}d` : text;
}

function formatDistance(meters) {
  if (meters === null || meters === undefined) return "—";
  const km = meters / 1000;
  return `${km.toLocaleString(undefined, { maximumFractionDigits: km < 100 ? 1 : 0 })} km`;
}

function formatBytes(bytes) {
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
}

function debounce(fn, wait) {
  let timer = 0;
  return (...args) => {
    clearTimeout(timer);
    timer = setTimeout(() => fn(...args), wait);
  };
}

/* Start-up */

document.addEventListener("DOMContentLoaded", init);

async function init() {
  bindEvents();
  try {
    state.config = await api("/api/config");
  } catch (error) {
    setConnection("off", "Planner not reachable");
    showError("The planner could not start", error.message);
    return;
  }
  applyDefaults();
  restoreForm();
  updateConnection();
}

function bindEvents() {
  $("#plan-form").addEventListener("submit", onPlan);
  $("#demo-button").addEventListener("click", onDemo);
  $("#file").addEventListener("change", (event) => setFile(event.target.files[0] || null));
  $("#file-clear").addEventListener("click", () => setFile(null));
  const zone = $("#dropzone");
  for (const type of ["dragenter", "dragover"]) zone.addEventListener(type, () => zone.classList.add("dragging"));
  for (const type of ["dragleave", "drop"]) zone.addEventListener(type, () => zone.classList.remove("dragging"));
  // A file dropped anywhere else on the page is used too, instead of the browser opening it.
  window.addEventListener("dragover", (event) => {
    if (event.target !== $("#file")) event.preventDefault();
  });
  window.addEventListener("drop", (event) => {
    if (event.target === $("#file")) return;
    event.preventDefault();
    const file = event.dataTransfer?.files?.[0];
    if (file) setFile(file);
  });
  for (const id of FIELDS) $(`#${id}`).addEventListener("change", saveForm);
  $("#start_time").addEventListener("change", () => {
    if (state.plan) renderRoutes(state.plan);
  });
  $("#copy-button").addEventListener("click", copyPlan);
  $("#print-button").addEventListener("click", () => window.print());
  window.addEventListener(
    "resize",
    debounce(() => {
      if (state.plan && state.map?.kind === "schematic") drawSchematic(state.plan);
    }, 200),
  );
}

async function api(path, options = {}) {
  const headers = options.body === undefined ? {} : { "Content-Type": "application/json" };
  let response;
  try {
    response = await fetch(path, { ...options, headers });
  } catch {
    throw new Error("The planner is not reachable. Is it still running?");
  }
  let payload = null;
  try {
    payload = await response.json();
  } catch {
    payload = null;
  }
  if (!response.ok) throw new Error(payload?.error || `The planner answered with HTTP ${response.status}.`);
  return payload;
}

function applyDefaults() {
  const { defaults, limits, capacity } = state.config;
  for (const [name, value] of Object.entries(defaults)) {
    const input = $(`#${name}`);
    if (input) input.value = value;
  }
  for (const [name, [low, high]] of Object.entries(limits)) {
    const input = $(`#${name}`);
    if (input) Object.assign(input, { min: low, max: high });
  }
  $("#capacity").textContent = capacity;
}

function saveForm() {
  const values = Object.fromEntries(FIELDS.map((id) => [id, $(`#${id}`).value]));
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(values));
  } catch {
    /* Storage may be unavailable; the form still works. */
  }
}

function restoreForm() {
  let values = null;
  try {
    values = JSON.parse(localStorage.getItem(STORAGE_KEY) || "null");
  } catch {
    values = null;
  }
  if (!values || typeof values !== "object") return;
  for (const id of FIELDS) {
    if (typeof values[id] === "string" && values[id] !== "") $(`#${id}`).value = values[id];
  }
}

function setConnection(name, text) {
  $("#connection").dataset.state = name;
  $("#connection-text").textContent = text;
}

function updateConnection() {
  const config = state.config;
  if (!config) return;
  const callout = $("#setup-callout");
  if (!config.liveReady) {
    setConnection("off", "No Google Maps key · demo only");
    callout.replaceChildren(
      h("strong", {}, "Live planning needs a Google Maps key. "),
      "Add ", h("code", {}, "GOOGLE_MAPS_API_KEY"), " to the ", h("code", {}, ".env"),
      " file and restart the planner. The offline demo works without one.",
    );
    callout.hidden = false;
    return;
  }
  callout.hidden = true;
  if (state.mapsFailure) setConnection("warn", "Google Maps key found · map view limited");
  else setConnection("ok", "Google Maps key found");
}

/* Input */

function setFile(file) {
  if (file && !/\.xlsx$/i.test(file.name)) {
    showError("Choose an Excel workbook", "The planner reads .xlsx files with one pickup per row.");
    return;
  }
  state.file = file;
  $("#dropzone").hidden = Boolean(file);
  $("#file-chip").hidden = !file;
  if (file) {
    $("#file-name").textContent = file.name;
    $("#file-size").textContent = formatBytes(file.size);
    hideStatus();
  } else {
    $("#file").value = "";
  }
}

function readSettings() {
  const number = (id) => {
    const raw = $(`#${id}`).value.trim();
    return raw === "" ? null : Number(raw);
  };
  return {
    depot_name: $("#depot_name").value.trim(),
    depot_address: $("#depot_address").value.trim(),
    max_days: number("max_days"),
    max_minutes: number("max_minutes"),
    buffer_minutes: number("buffer_minutes"),
    search_seconds: number("search_seconds"),
  };
}

function readAsBase64(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result).split(",", 2)[1] || "");
    reader.onerror = () => reject(new Error("The file could not be read. Please choose it again."));
    reader.readAsDataURL(file);
  });
}

async function onPlan(event) {
  event.preventDefault();
  if (state.busy) return;
  saveForm();
  const settings = readSettings();
  const address = $("#depot_address");
  address.classList.remove("invalid");
  if (!state.file) {
    showError("Choose your pickups first", "Drop an Excel workbook into step 1, or download the example to see the format.");
    return;
  }
  if (!settings.depot_address) {
    address.classList.add("invalid");
    address.focus();
    showError("Enter the depot address", "Every route starts and ends at the depot, so Google Maps needs its address.");
    return;
  }
  setBusy(true);
  const started = Date.now();
  showProgress("Reading the spreadsheet…", started);
  try {
    const workbook = await readAsBase64(state.file);
    const { job } = await api("/api/plan", { method: "POST", body: JSON.stringify({ workbook, settings }) });
    const plan = await waitForJob(job, started);
    hideStatus();
    renderPlan(plan);
  } catch (error) {
    showError("Could not create a plan", error.message);
  } finally {
    setBusy(false);
  }
}

async function waitForJob(id, started) {
  for (;;) {
    await new Promise((resolve) => setTimeout(resolve, 400));
    const job = await api(`/api/jobs/${encodeURIComponent(id)}`);
    if (job.state === "done") return job.result;
    if (job.state === "failed") throw new Error(job.error || "Planning failed.");
    updateProgress(job.progress, started);
  }
}

async function onDemo() {
  if (state.busy) return;
  setBusy(true);
  try {
    const plan = await api("/api/demo", { method: "POST", body: "{}" });
    hideStatus();
    renderPlan(plan);
  } catch (error) {
    showError("The demo could not run", error.message);
  } finally {
    setBusy(false);
  }
}

function setBusy(busy) {
  state.busy = busy;
  $("#plan-button").disabled = busy;
  $("#demo-button").disabled = busy;
  $("#plan-button span").textContent = busy ? "Planning…" : "Plan routes";
}

/* Status */

function showProgress(message, started) {
  const box = $("#status");
  box.className = "status card";
  box.replaceChildren(
    h("div", { class: "status-head" }, h("span", { class: "spinner" }), h("strong", {}, "Planning routes"), h("span", { class: "elapsed" }, "0 s")),
    h("ol", { class: "steps" }, STEPS.map((step) => h("li", {}, h("span", { class: "step-dot" }), h("span", {}, step.label), h("span", { class: "step-detail" })))),
  );
  box.hidden = false;
  updateProgress(message, started);
}

function updateProgress(message, started) {
  const box = $("#status");
  const current = STEPS.findIndex((step) => step.match.test(message || ""));
  box.querySelectorAll(".steps li").forEach((item, index) => {
    item.classList.toggle("done", current > index);
    item.classList.toggle("active", current === index);
    const count = current === index ? /(\d+ of \d+)/.exec(message || "") : null;
    item.querySelector(".step-detail").textContent = count ? count[1] : "";
  });
  const elapsed = box.querySelector(".elapsed");
  if (elapsed) elapsed.textContent = `${Math.round((Date.now() - started) / 1000)} s`;
}

function showError(title, message) {
  const box = $("#status");
  box.className = "status card error";
  box.replaceChildren(h("div", { class: "status-head" }, icon("alert"), h("strong", {}, title)), h("p", {}, message));
  box.hidden = false;
  box.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

function hideStatus() {
  $("#status").hidden = true;
}

/* Results */

function renderPlan(plan) {
  state.plan = plan;
  state.focusDay = null;
  state.hoverDay = null;
  $("#empty").hidden = true;
  $("#plan").hidden = false;
  const { totals } = plan;
  $("#plan-caption").textContent = plan.synthetic
    ? `Offline demo · ${plural(totals.pickups, "pickup")} in ${plural(totals.days, "day")}`
    : `${plural(totals.pickups, "pickup")} in ${plural(totals.days, "day")}, starting from ${plan.depot.name}`;
  renderStats(plan);
  renderNotices(plan);
  renderLegend(plan);
  renderRoutes(plan);
  renderMap(plan);
  if (window.matchMedia("(max-width: 1080px)").matches) $("#results").scrollIntoView({ behavior: "smooth" });
}

function renderStats(plan) {
  const { totals, capacity } = plan;
  const used = totals.days ? Math.round((100 * totals.load) / (totals.days * capacity)) : 0;
  const tiles = [
    ["Days", String(totals.days), plural(totals.pickups, "pickup")],
    ["Tyres collected", String(totals.load), `${used}% of capacity used`],
    ["Driving", formatDuration(totals.travel_seconds), "without live traffic"],
    ["Distance", formatDistance(totals.distance_meters), totals.distance_meters === null ? "not available" : "by road"],
    ["Working time", formatDuration(totals.total_seconds), "driving, stops and buffers"],
  ];
  $("#stats").replaceChildren(
    ...tiles.map(([label, value, sub]) =>
      h("div", { class: "stat" }, h("div", { class: "label" }, label), h("div", { class: "value" }, value), h("div", { class: "sub" }, sub)),
    ),
  );
}

function renderNotices(plan) {
  $("#notices").replaceChildren(...plan.warnings.map((text) => h("div", { class: "notice" }, icon("info"), h("span", {}, text))));
}

function renderLegend(plan) {
  const chips = [h("button", { type: "button", class: "chip", "aria-pressed": "true", onclick: () => focusDay(null) }, "All days")];
  plan.routes.forEach((route, index) => {
    chips.push(
      h(
        "button",
        {
          type: "button",
          class: "chip",
          "aria-pressed": "false",
          vars: { route: routeColor(index) },
          onclick: () => focusDay(state.focusDay === route.day ? null : route.day),
          onmouseenter: () => hoverDay(route.day),
          onmouseleave: () => hoverDay(null),
        },
        h("span", { class: "swatch" }),
        `Day ${route.day}`,
        h("small", {}, plural(route.load, "tyre")),
      ),
    );
  });
  $("#legend").replaceChildren(...chips);
}

function renderRoutes(plan) {
  const onMap = Boolean(plan.depot.position);
  $("#routes").replaceChildren(...plan.routes.map((route, index) => routeCard(plan, route, index, onMap)));
  applyEmphasis();
}

const metric = (label, value) => h("div", { class: "metric" }, h("span", {}, label), h("strong", {}, value));

function routeCard(plan, route, index, onMap) {
  const percent = Math.min(100, Math.round((100 * route.load) / plan.capacity));
  const depotRow = (time, title, meta) =>
    h("li", {}, h("time", {}, time), h("span", { class: "node depot" }, icon("home", "")), h("div", {}, h("div", { class: "stop-name" }, title), h("div", { class: "stop-meta" }, meta)));
  const stops = route.stops.map((stop, stopIndex) => {
    const show = () => focusStop(route.day, stopIndex);
    return h(
      "li",
      onMap
        ? {
            class: "stop",
            tabindex: "0",
            role: "button",
            "aria-label": `Show stop ${stopIndex + 1}, ${stop.name}, on the map`,
            onclick: show,
            onkeydown: (event) => {
              if (event.key === "Enter" || event.key === " ") {
                event.preventDefault();
                show();
              }
            },
          }
        : {},
      h("time", {}, formatClock(stop.arrival_seconds)),
      h("span", { class: "node" }, String(stopIndex + 1)),
      h(
        "div",
        {},
        h("div", { class: "stop-name" }, stop.name),
        h("div", { class: "stop-meta" }, stop.address),
        h(
          "div",
          { class: "stop-meta" },
          h("span", { class: "tyres" }, plural(stop.tyres, "tyre")),
          ` · ${formatDuration(stop.drive_seconds)} drive · leaves ${formatClock(stop.departure_seconds)}`,
        ),
      ),
    );
  });
  const actions = route.links.map((href, part) =>
    h(
      "a",
      { class: "button small maps", href, target: "_blank", rel: "noopener noreferrer" },
      icon("pin"),
      route.links.length === 1 ? "Open in Google Maps" : `Google Maps · part ${part + 1} of ${route.links.length}`,
    ),
  );
  if (onMap) {
    actions.push(h("button", { type: "button", class: "button small ghost", onclick: () => focusDay(route.day, true) }, icon("target"), "Show on map"));
  }
  return h(
    "article",
    {
      class: "card route-card",
      vars: { route: routeColor(index) },
      dataset: { day: route.day },
      onmouseenter: () => hoverDay(route.day),
      onmouseleave: () => hoverDay(null),
    },
    h(
      "header",
      { class: "route-head" },
      h("div", { class: "day-badge" }, h("span", { class: "swatch" }), `Day ${route.day}`),
      h("span", { class: "time-range" }, `${formatClock(0)} – ${formatClock(route.return_seconds)}`),
    ),
    h(
      "div",
      { class: "capacity" },
      h("div", { class: "capacity-label" }, h("span", {}, "Load"), h("span", {}, h("strong", {}, String(route.load)), ` / ${plan.capacity} tyres`)),
      h("div", { class: "capacity-bar" }, h("span", { style: `width: ${percent}%` })),
    ),
    h(
      "div",
      { class: "metrics" },
      metric("Driving", formatDuration(route.travel_seconds)),
      metric("Stops + buffer", formatDuration(route.service_seconds)),
      metric("Distance", formatDistance(route.distance_meters)),
    ),
    h(
      "ol",
      { class: "timeline" },
      depotRow(formatClock(0), `Leave ${plan.depot.name}`, plan.depot.address),
      stops,
      depotRow(formatClock(route.return_seconds), `Back at ${plan.depot.name}`, `${formatDuration(route.return_drive_seconds)} drive`),
    ),
    actions.length ? h("div", { class: "route-actions" }, actions) : null,
  );
}

async function copyPlan() {
  if (!state.plan) return;
  const button = $("#copy-button");
  try {
    await navigator.clipboard.writeText(state.plan.text);
    button.textContent = "Copied";
  } catch {
    button.textContent = "Copy failed";
  }
  setTimeout(() => {
    button.textContent = "Copy as text";
  }, 1600);
}

/* Map: emphasis and focus shared by the Google map and the schematic fallback */

function hoverDay(day) {
  state.hoverDay = day;
  applyEmphasis();
}

function focusDay(day, scroll = false) {
  state.focusDay = day;
  document.querySelectorAll("#legend .chip").forEach((chip, index) => {
    const pressed = index === 0 ? day === null : state.plan.routes[index - 1].day === day;
    chip.setAttribute("aria-pressed", String(pressed));
  });
  applyEmphasis();
  const map = state.map;
  if (map?.kind === "google") {
    const bounds = day === null ? map.all : map.layers.get(day)?.bounds;
    if (bounds) map.map.fitBounds(bounds, FIT_PADDING);
  }
  if (scroll) $("#map-card").scrollIntoView({ behavior: "smooth", block: "nearest" });
}

function applyEmphasis() {
  const emphasis = state.hoverDay ?? state.focusDay;
  document.querySelectorAll(".route-card").forEach((card) => {
    card.classList.toggle("emphasis", Number(card.dataset.day) === emphasis);
  });
  const map = state.map;
  if (!map) return;
  if (map.kind === "google") {
    for (const [day, layer] of map.layers) {
      const visible = state.focusDay === null || state.focusDay === day;
      const dim = emphasis !== null && emphasis !== day;
      layer.casing.setOptions({ visible, strokeOpacity: dim ? 0.3 : 0.95 });
      layer.line.setOptions({ visible, strokeOpacity: dim ? 0.25 : 0.95, zIndex: emphasis === day ? 6 : 3 });
      for (const marker of layer.markers) {
        if (Boolean(marker.map) !== visible) marker.map = visible ? map.map : null;
        marker.content.classList.toggle("dim", dim);
      }
    }
  } else {
    map.root.classList.toggle("has-emphasis", emphasis !== null);
    map.root.querySelectorAll(".s-route").forEach((group) => {
      const day = Number(group.dataset.day);
      group.classList.toggle("emphasis", day === emphasis);
      group.style.display = state.focusDay === null || state.focusDay === day ? "" : "none";
    });
  }
}

function focusStop(day, index) {
  if (state.focusDay !== null && state.focusDay !== day) focusDay(null);
  const map = state.map;
  if (!map) return;
  $("#map-card").scrollIntoView({ behavior: "smooth", block: "nearest" });
  if (map.kind === "google") {
    const marker = map.layers.get(day)?.markers[index];
    if (!marker) return;
    map.map.panTo(marker.position);
    if (map.map.getZoom() < 13) map.map.setZoom(14);
    openStopInfo(day, index);
    pulse(marker.content);
  } else {
    const node = map.root.querySelector(`.s-stops [data-day="${day}"] [data-index="${index}"]`);
    if (node) pulse(node);
  }
}

function pulse(node) {
  node.classList.remove("pulse");
  node.getBoundingClientRect();
  node.classList.add("pulse");
  setTimeout(() => node.classList.remove("pulse"), 2600);
}

function routePath(plan, route) {
  if (route.path && route.path.length) return route.path.map(([lat, lng]) => ({ lat, lng }));
  return [plan.depot.position, ...route.stops.map((stop) => stop.position), plan.depot.position];
}

function setMapNote(...children) {
  $("#map-note").replaceChildren(...children);
}

async function renderMap(plan) {
  const card = $("#map-card");
  if (state.map?.kind === "google") clearGoogleMap(state.map);
  state.map = null;
  if (!plan.depot.position) {
    card.hidden = true;
    $("#map").replaceChildren();
    return;
  }
  card.hidden = false;
  const straight = plan.routes.some((route) => !route.path);
  const lines = straight ? "Straight lines join stops where road shapes were unavailable." : "Road shapes from the Google Routes API.";
  if (state.config?.mapsKey && !state.mapsFailure) {
    $("#map").replaceChildren(h("div", { class: "map-loading" }, h("span", { class: "spinner" }), "Loading Google Maps…"));
    setMapNote();
    try {
      if (await drawGoogleMap(plan)) setMapNote(`${lines} Times assume no live traffic.`);
      return;
    } catch (error) {
      if (!state.mapsFailure) {
        state.mapsFailure = "load";
        state.mapsError = error.message;
        updateConnection();
      }
    }
  }
  if (state.plan === plan) showSchematic(plan);
}

function showSchematic(plan) {
  drawSchematic(plan);
  if (!state.config?.mapsKey) {
    setMapNote("Schematic view. Add a Google Maps key to see the routes on Google Maps.");
  } else if (state.mapsFailure === "auth") {
    setMapNote(
      "Schematic view: Google refused the interactive map for this key. Enable the ",
      h("a", { href: MAPS_JS_CONSOLE, target: "_blank", rel: "noopener noreferrer" }, "Maps JavaScript API"),
      ", allow it in the key's API restrictions, then reload this page. The Google Maps links below work either way.",
    );
  } else {
    setMapNote(`Schematic view: ${state.mapsError || "Google Maps is unavailable."} The Google Maps links below work either way.`);
  }
}

/* Google map */

function loadGoogleMaps(key) {
  if (!mapsLoader) {
    mapsLoader = new Promise((resolve, reject) => {
      window.__tyreRouteMapsReady = resolve;
      const params = new URLSearchParams({ key, v: "weekly", loading: "async", callback: "__tyreRouteMapsReady" });
      const script = document.createElement("script");
      script.src = `https://maps.googleapis.com/maps/api/js?${params}`;
      script.async = true;
      script.onerror = () => {
        mapsLoader = null;
        script.remove();
        reject(new Error("Google Maps could not be loaded. Check the internet connection."));
      };
      document.head.append(script);
    });
  }
  return mapsLoader;
}

// Google calls this when the key may not use the Maps JavaScript API. Leave that map's markers
// alone: Google's marker code throws once the key is refused. The schematic replaces the whole map.
window.gm_authFailure = () => {
  state.mapsFailure = "auth";
  updateConnection();
  if (state.plan?.depot.position) showSchematic(state.plan);
};

// Resolves once the map tiles have loaded, or after 10 seconds at the latest. A refused key never
// loads tiles, so the routes are not put on a map that Google is about to switch off.
function mapReady(map, event) {
  return new Promise((resolve) => {
    const timer = setTimeout(resolve, 10000);
    event.addListenerOnce(map, "tilesloaded", () => {
      clearTimeout(timer);
      resolve();
    });
  });
}

function clearGoogleMap(view) {
  view.info.close();
  view.depot.map = null;
  for (const layer of view.layers.values()) {
    layer.casing.setMap(null);
    layer.line.setMap(null);
    for (const marker of layer.markers) marker.map = null;
  }
}

async function drawGoogleMap(plan) {
  await loadGoogleMaps(state.config.mapsKey);
  const [{ Map: GoogleMap, InfoWindow, Polyline, RenderingType }, { LatLngBounds, event }, { AdvancedMarkerElement }] = await Promise.all([
    google.maps.importLibrary("maps"),
    google.maps.importLibrary("core"),
    google.maps.importLibrary("marker"),
  ]);
  if (state.plan !== plan || state.mapsFailure) return false;
  const canvas = h("div", { class: "map-canvas" });
  $("#map").replaceChildren(canvas);
  const map = new GoogleMap(canvas, {
    mapId: state.config.mapId,
    // Vector maps zoom in fractions, so routes fill the map; without WebGL Google falls back to raster.
    renderingType: RenderingType.VECTOR,
    center: plan.depot.position,
    zoom: 10,
    mapTypeControl: false,
    streetViewControl: false,
    clickableIcons: false,
  });
  await mapReady(map, event);
  if (state.plan !== plan || state.mapsFailure) return false;
  const info = new InfoWindow();
  const all = new LatLngBounds();
  all.extend(plan.depot.position);
  const layers = new Map();
  plan.routes.forEach((route, index) => {
    const color = routeColor(index);
    const path = routePath(plan, route);
    const bounds = new LatLngBounds();
    for (const point of path) {
      bounds.extend(point);
      all.extend(point);
    }
    const casing = new Polyline({ map, path, clickable: false, strokeColor: "#ffffff", strokeOpacity: 0.95, strokeWeight: 9, zIndex: 2 });
    const line = new Polyline({ map, path, clickable: false, strokeColor: color, strokeOpacity: 0.95, strokeWeight: route.path ? 5 : 3, zIndex: 3 });
    const markers = route.stops.map((stop, stopIndex) => {
      const marker = new AdvancedMarkerElement({
        map,
        position: stop.position,
        content: h("div", { class: "pin", vars: { route: color } }, String(stopIndex + 1)),
        title: `Day ${route.day} · ${stopIndex + 1}. ${stop.name}`,
        zIndex: 100 + stopIndex,
        gmpClickable: true,
      });
      marker.addEventListener("gmp-click", () => openStopInfo(route.day, stopIndex));
      return marker;
    });
    layers.set(route.day, { casing, line, markers, bounds });
  });
  const depot = new AdvancedMarkerElement({
    map,
    position: plan.depot.position,
    content: h("div", { class: "pin depot" }, icon("home", "")),
    title: plan.depot.name,
    zIndex: 1000,
    gmpClickable: true,
  });
  depot.addEventListener("gmp-click", () => {
    info.setContent(
      h("div", { class: "iw", vars: { route: "#0f172a" } }, h("div", { class: "iw-kicker" }, "Depot"), h("strong", {}, plan.depot.name), h("div", {}, plan.depot.address)),
    );
    info.open({ map, anchor: depot });
  });
  map.fitBounds(all, FIT_PADDING);
  state.map = { kind: "google", map, info, layers, all, depot };
  applyEmphasis();
  return true;
}

function openStopInfo(day, index) {
  const map = state.map;
  const routeIndex = state.plan.routes.findIndex((route) => route.day === day);
  const route = state.plan.routes[routeIndex];
  const stop = route.stops[index];
  map.info.setContent(
    h(
      "div",
      { class: "iw", vars: { route: routeColor(routeIndex) } },
      h("div", { class: "iw-kicker" }, `Day ${day} · Stop ${index + 1}`),
      h("strong", {}, stop.name),
      h("div", {}, stop.address),
      h("div", { class: "iw-meta" }, `${formatClock(stop.arrival_seconds)}–${formatClock(stop.departure_seconds)} · ${plural(stop.tyres, "tyre")}`),
    ),
  );
  map.info.open({ map: map.map, anchor: map.layers.get(day).markers[index] });
}

/* Schematic map: the same routes drawn without Google's map tiles */

function drawSchematic(plan) {
  const container = $("#map");
  const width = Math.max(container.clientWidth, 320);
  const height = Math.max(container.clientHeight, 280);
  const routes = plan.routes.map((route, index) => ({ route, color: routeColor(index), path: routePath(plan, route) }));
  const points = routes.flatMap((item) => item.path).concat(plan.depot.position);
  let [minLat, maxLat, minLng, maxLng] = [Infinity, -Infinity, Infinity, -Infinity];
  for (const point of points) {
    minLat = Math.min(minLat, point.lat);
    maxLat = Math.max(maxLat, point.lat);
    minLng = Math.min(minLng, point.lng);
    maxLng = Math.max(maxLng, point.lng);
  }
  const kx = Math.cos((((minLat + maxLat) / 2) * Math.PI) / 180);
  const spanX = Math.max((maxLng - minLng) * kx, 1e-4);
  const spanY = Math.max(maxLat - minLat, 1e-4);
  const pad = 44;
  const scale = Math.min((width - 2 * pad) / spanX, (height - 2 * pad) / spanY);
  const offsetX = (width - spanX * scale) / 2;
  const offsetY = (height - spanY * scale) / 2;
  const project = (point) => [offsetX + (point.lng - minLng) * kx * scale, offsetY + (maxLat - point.lat) * scale];
  const polyline = (path) => path.map((point) => project(point).map((value) => value.toFixed(1)).join(",")).join(" ");
  const at = (point) => {
    const [x, y] = project(point);
    return `translate(${x.toFixed(1)} ${y.toFixed(1)})`;
  };

  const lineLayer = svg("g", { class: "s-lines" });
  const stopLayer = svg("g", { class: "s-stops" });
  for (const { route, color, path } of routes) {
    lineLayer.append(
      svg(
        "g",
        { class: "s-route", dataset: { day: route.day }, vars: { route: color } },
        svg("polyline", { class: "s-casing", points: polyline(path) }),
        svg("polyline", { class: route.path ? "s-line" : "s-line straight", points: polyline(path) }),
      ),
    );
    stopLayer.append(
      svg(
        "g",
        { class: "s-route", dataset: { day: route.day }, vars: { route: color } },
        route.stops.map((stop, index) =>
          svg(
            "g",
            { class: "s-stop", dataset: { index }, transform: at(stop.position) },
            svg("title", {}, `Day ${route.day} · ${index + 1}. ${stop.name}`),
            svg("circle", { r: 11 }),
            svg("text", {}, String(index + 1)),
          ),
        ),
      ),
    );
  }
  const house = icon("home", "");
  setProps(house, { x: -8, y: -8, width: 16, height: 16, style: "color: #fff" });
  const root = svg(
    "svg",
    { class: "schematic", viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": "Schematic map of the planned routes" },
    svg("defs", {}, svg("pattern", { id: "schematic-dots", width: 22, height: 22, patternUnits: "userSpaceOnUse" }, svg("circle", { cx: 2, cy: 2, r: 1.2, class: "grid-dot" }))),
    svg("rect", { width, height, fill: "url(#schematic-dots)" }),
    lineLayer,
    stopLayer,
    svg("g", { class: "s-depot", transform: at(plan.depot.position) }, svg("title", {}, plan.depot.name), svg("rect", { x: -14, y: -14, width: 28, height: 28, rx: 8 }), house),
  );
  container.replaceChildren(root);
  state.map = { kind: "schematic", root };
  applyEmphasis();
}
