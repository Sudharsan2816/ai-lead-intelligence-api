// API values are untrusted text: they only ever reach the page through
// textContent, never innerHTML.
const LABELS = ["HOT", "WARM", "COLD"];
const NAMES = { HOT: "Hot", WARM: "Warm", COLD: "Cold" };
const PAGE_SIZE = 20;
const TOKEN_KEY = "lead-dashboard-token";

const $ = (id) => document.getElementById(id);
const state = { label: "", offset: 0, daily: [] };
const number = new Intl.NumberFormat();
const dateTime = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });
const utcDay = new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", timeZone: "UTC" });

function el(tag, className, ...children) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  node.append(...children);
  return node;
}

function labelTag(label) {
  return el("span", "label", el("span", `key ${label}`), NAMES[label]);
}

const seconds = (ms) => (ms == null ? "–" : `${(ms / 1000).toFixed(2)} s`);
const count = (value) => (value == null ? "–" : number.format(value));

// --- API -------------------------------------------------------------------

class SignedOutError extends Error {}

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(path, {
      ...options,
      headers: { "Content-Type": "application/json", "X-API-Key": sessionStorage.getItem(TOKEN_KEY) ?? "" },
    });
  } catch {
    throw new Error("Could not reach the server. Check your connection and try again.");
  }
  if (response.status === 401) {
    signOut("That token was not accepted. Check it and try again.");
    throw new SignedOutError();
  }
  const body = await response.json().catch(() => null);
  if (!response.ok) {
    const detail = body?.detail;
    throw new Error(
      typeof detail === "string" ? `${detail}.`
        : Array.isArray(detail) ? detail.map((item) => `${item.loc.at(-1)}: ${item.msg}`).join(". ")
          : `The server returned an error (${response.status}).`,
    );
  }
  return body;
}

function report(target, error) {
  if (!(error instanceof SignedOutError)) $(target).textContent = error.message;
}

// --- Sign-in ---------------------------------------------------------------

function signOut(message = "") {
  sessionStorage.removeItem(TOKEN_KEY);
  $("app").hidden = true;
  $("sign-in").hidden = false;
  $("sign-in-error").textContent = message;
  $("result").hidden = true;
  $("classify-form").reset();
  $("token").focus();
}

function showApp() {
  $("sign-in").hidden = true;
  $("app").hidden = false;
  loadAll();
}

// --- Loading ---------------------------------------------------------------

// Only the newest request of each kind may render, so that a slow response
// cannot overwrite the result of a later filter change.
const newest = {};

async function load(kind, container, path, render) {
  const request = (newest[kind] = Symbol());
  $(container).classList.add("loading");
  try {
    const body = await api(path);
    if (newest[kind] === request) render(body);
  } catch (error) {
    if (newest[kind] === request) report("load-error", error);
  } finally {
    if (newest[kind] === request) $(container).classList.remove("loading");
  }
}

const loadStats = () => load("stats", "overview", `/stats?days=${$("days").value}`, renderStats);

function loadLeads() {
  const query = new URLSearchParams({ days: $("days").value, limit: PAGE_SIZE, offset: state.offset });
  if (state.label) query.set("label", state.label);
  return load("leads", "leads", `/leads?${query}`, renderLeads);
}

function loadAll() {
  $("load-error").textContent = "";
  return Promise.all([loadStats(), loadLeads()]);
}

// --- Overview --------------------------------------------------------------

function tile(name, value, note) {
  return el("div", "card", el("dt", "", name), el("dd", "value", value), el("dd", "hint", note));
}

function renderStats(stats) {
  const hot = stats.leads_by_label.HOT;
  const share = stats.leads ? Math.round((hot / stats.leads) * 100) : 0;
  const hasTokens = stats.avg_input_tokens != null && stats.avg_output_tokens != null;
  $("tiles").replaceChildren(
    tile("Active leads", count(stats.leads), `${count(stats.classifications)} classifications`),
    tile("Hot leads", count(hot), `${share}% of active leads`),
    tile("Median response time", seconds(stats.latency_p50_ms), `95th percentile ${seconds(stats.latency_p95_ms)}`),
    tile(
      "Tokens per classification",
      hasTokens ? count(stats.avg_input_tokens + stats.avg_output_tokens) : "–",
      hasTokens ? `${count(stats.avg_input_tokens)} in, ${count(stats.avg_output_tokens)} out` : "Not reported",
    ),
  );
  state.daily = stats.daily;
  $("chart-rows").replaceChildren(
    ...stats.daily.toReversed().map((day) =>
      el("tr", "", el("td", "", utcDay.format(new Date(day.date))),
        ...LABELS.map((label) => el("td", "num", count(day[label])))),
    ),
  );
  drawChart();
}

// --- Chart -----------------------------------------------------------------

function svg(tag, attributes, text) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  if (text != null) node.textContent = text;
  return node;
}

const total = (day) => LABELS.reduce((sum, label) => sum + day[label], 0);

// Whole-number ticks, because the axis counts classifications.
function axisStep(max) {
  const rough = Math.max(1, max / 4);
  const power = 10 ** Math.floor(Math.log10(rough));
  return [1, 2, 5, 10].map((n) => n * power).find((step) => step >= rough);
}

function bar(x, y, width, height, rounded) {
  const r = rounded ? Math.min(4, height, width / 2) : 0;
  return `M${x},${y + height}V${y + r}q0,${-r} ${r},${-r}H${x + width - r}q${r},0 ${r},${r}V${y + height}Z`;
}

function drawChart() {
  const chart = $("chart");
  hideTooltip();
  const { clientWidth: width, clientHeight: height } = chart;
  if (!width) return;
  const days = state.daily;
  const max = Math.max(0, ...days.map(total));
  if (!max) {
    chart.replaceChildren(el("p", "empty", "No classifications in this period. Classify a lead to add the first one."));
    return;
  }

  const step = axisStep(max);
  const top = Math.ceil(max / step) * step;
  const plot = { left: 12 + 8 * count(top).length, top: 10, right: width - 4, bottom: height - 26 };
  const y = (value) => plot.bottom - (value / top) * (plot.bottom - plot.top);
  const band = (plot.right - plot.left) / days.length;
  const barWidth = Math.min(24, Math.max(2, band - 2));
  const all = days.reduce((sum, day) => sum + total(day), 0);
  const root = svg("svg", {
    tabindex: 0, role: "img",
    "aria-label": `${count(all)} classifications over ${days.length} days, at most ${count(max)} in a day. Use the arrow keys to read each day.`,
  });

  for (let value = 0; value <= top; value += step) {
    root.append(
      svg("line", { class: value ? "grid" : "axis", x1: plot.left, x2: plot.right, y1: y(value), y2: y(value) }),
      svg("text", { x: plot.left - 8, y: y(value) + 4, "text-anchor": "end" }, count(value)),
    );
  }

  const every = Math.ceil(64 / band);
  const hovers = days.map((day, index) => {
    const left = plot.left + index * band;
    const center = left + band / 2;
    const hover = svg("rect", { class: "hover", x: left, y: plot.top, width: band, height: plot.bottom - plot.top });
    root.append(hover);

    // Stack upwards from cold to hot; only the top segment is rounded.
    const parts = LABELS.toReversed().filter((label) => day[label]);
    let base = 0;
    parts.forEach((label, position) => {
      const gap = position ? 2 : 0;
      const bottom = y(base) - gap;
      base += day[label];
      const size = Math.max(1, bottom - y(base));
      root.append(svg("path", {
        class: label,
        d: bar(center - barWidth / 2, bottom - size, barWidth, size, position === parts.length - 1),
      }));
    });

    // Count labels back from today, so the latest day is always named.
    if ((days.length - 1 - index) % every === 0 && center - 22 > 0) {
      const last = center + 24 > width;
      root.append(svg("text", {
        x: last ? width : center, y: height - 6, "text-anchor": last ? "end" : "middle",
      }, utcDay.format(new Date(day.date))));
    }
    return hover;
  });

  let active = -1;
  function select(index) {
    hovers[active]?.classList.remove("on");
    active = index;
    if (index < 0) return hideTooltip();
    hovers[index].classList.add("on");
    showTooltip(days[index], hovers[index].getBoundingClientRect());
  }
  root.addEventListener("pointermove", (event) => {
    const x = event.clientX - root.getBoundingClientRect().left;
    const index = Math.floor((x - plot.left) / band);
    select(index >= 0 && index < days.length ? index : -1);
  });
  root.addEventListener("pointerleave", () => select(-1));
  root.addEventListener("focus", () => {
    if (root.matches(":focus-visible")) select(days.length - 1);
  });
  root.addEventListener("blur", () => select(-1));
  root.addEventListener("keydown", (event) => {
    const move = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!move) return;
    event.preventDefault();
    select(Math.min(days.length - 1, Math.max(0, (active < 0 ? days.length : active) + move)));
  });
  chart.replaceChildren(root);
}

function showTooltip(day, target) {
  const tooltip = $("tooltip");
  tooltip.replaceChildren(
    el("p", "", utcDay.format(new Date(day.date))),
    ...LABELS.map((label) =>
      el("div", "", el("span", `stroke ${label}`), el("strong", "", count(day[label])), el("span", "", NAMES[label]))),
  );
  tooltip.hidden = false;
  const { offsetWidth: width } = tooltip;
  const right = target.right + 8;
  tooltip.style.left = `${right + width > innerWidth - 8 ? Math.max(8, target.left - width - 8) : right}px`;
  tooltip.style.top = `${target.top + 8}px`;
}

function hideTooltip() {
  $("tooltip").hidden = true;
}

// --- Leads -----------------------------------------------------------------

function leadRow(lead) {
  const latest = lead.latest_classification;
  const active = latest && latest.created_at > lead.created_at ? latest.created_at : lead.created_at;
  const tokens = latest && (latest.input_tokens != null || latest.output_tokens != null);
  const who = el("td", "", el("div", "main", lead.email ?? "No email given"));
  if (lead.company) who.append(el("div", "hint", lead.company));
  return el("tr", "",
    who,
    el("td", "", latest ? labelTag(latest.label) : "Not classified"),
    el("td", "", lead.source ?? "–"),
    el("td", "", dateTime.format(new Date(active))),
    el("td", "num", seconds(latest?.latency_ms)),
    el("td", "num", tokens ? `${count(latest.input_tokens)} / ${count(latest.output_tokens)}` : "–"),
    el("td", "", latest?.model ?? "–"),
  );
}

function renderLeads({ total: matches, items }) {
  // The list can shrink between requests; step back rather than show nothing.
  if (!items.length && matches && state.offset) {
    state.offset = Math.floor((matches - 1) / PAGE_SIZE) * PAGE_SIZE;
    loadLeads();
    return;
  }
  $("lead-rows").replaceChildren(...items.map(leadRow));
  $("leads-empty").hidden = items.length > 0;
  $("leads-empty").textContent = state.label
    ? `No ${NAMES[state.label].toLowerCase()} leads in this period.`
    : "No leads in this period.";
  $("page-info").textContent = items.length
    ? `${count(state.offset + 1)}–${count(state.offset + items.length)} of ${count(matches)}`
    : "";
  $("previous").disabled = state.offset === 0;
  $("next").disabled = state.offset + items.length >= matches;
}

// --- Classify --------------------------------------------------------------

function renderResult(result) {
  const parts = [
    el("p", "", labelTag(result.classification), ` with ${Math.round(result.confidence * 100)}% confidence`),
    el("p", "", result.reasoning),
    el("h3", "", "Suggested reply"),
    el("p", "reply", result.response),
  ];
  if (result.follow_up_question) {
    parts.push(el("h3", "", "Follow-up question"), el("p", "", result.follow_up_question));
  }
  if (!result.lead_id) {
    parts.push(el("p", "error", "This lead was not saved. Check the server's database connection."));
  }
  $("result").replaceChildren(...parts);
  $("result").hidden = false;
}

async function classify(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button");
  const lead = { source: "dashboard" };
  for (const [key, value] of new FormData(form)) if (value.trim()) lead[key] = value.trim();

  $("classify-error").textContent = "";
  $("result").hidden = true;
  button.disabled = true;
  button.textContent = "Classifying…";
  try {
    renderResult(await api("/classify-lead", { method: "POST", body: JSON.stringify(lead) }));
    form.reset();
    state.offset = 0;
    loadAll();
  } catch (error) {
    report("classify-error", error);
  } finally {
    button.disabled = false;
    button.textContent = "Classify lead";
  }
}

// --- Wiring ----------------------------------------------------------------

$("legend").append(...LABELS.map((label) => el("li", "", el("span", `key ${label}`), NAMES[label])));

$("sign-in-form").addEventListener("submit", (event) => {
  event.preventDefault();
  sessionStorage.setItem(TOKEN_KEY, $("token").value.trim());
  $("token").value = "";
  showApp();
});
$("sign-out").addEventListener("click", () => signOut());
$("refresh").addEventListener("click", loadAll);
$("days").addEventListener("change", () => {
  state.offset = 0;
  loadAll();
});
$("label-filter").addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  for (const other of $("label-filter").children) other.setAttribute("aria-pressed", String(other === button));
  state.label = button.dataset.label;
  state.offset = 0;
  loadLeads();
});
$("previous").addEventListener("click", () => {
  state.offset = Math.max(0, state.offset - PAGE_SIZE);
  loadLeads();
});
$("next").addEventListener("click", () => {
  state.offset += PAGE_SIZE;
  loadLeads();
});
$("classify-form").addEventListener("submit", classify);
new ResizeObserver(drawChart).observe($("chart"));

if (sessionStorage.getItem(TOKEN_KEY)) showApp();
else signOut();
