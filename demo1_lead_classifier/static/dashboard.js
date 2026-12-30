// API values are untrusted text: they only ever reach the page through
// textContent, never innerHTML.
const LABELS = ["HOT", "WARM", "COLD"];
const NAMES = { HOT: "Hot", WARM: "Warm", COLD: "Cold" };
const DETAILS = {
  property_type: "Property", scope: "Work wanted", budget: "Budget", timeline: "When", locality: "Area",
};
// Invented enquiries for demonstrations.
const EXAMPLES = {
  "Ready to start": {
    name: "Karthik", phone: "90000 00001",
    message: "Hi, we get possession of our 3BHK in Velachery next month. Need modular kitchen, 3 wardrobes and a TV unit. Budget is around 8 lakhs. Can someone come and take measurements this weekend?",
  },
  "Planning ahead": {
    name: "Divya", phone: "90000 00002",
    message: "We booked a flat in Medavakkam, handover is only end of next year. Just want to understand how you work and roughly what we should plan for a 2BHK.",
  },
  "Tamil enquiry": {
    name: "Meena", phone: "90000 00003",
    message: "வணக்கம், பெரும்பாக்கத்தில் எங்கள் 2BHK வீட்டிற்கு மாடுலர் கிச்சன் செய்ய வேண்டும். பட்ஜெட் 3 லட்சம். அடுத்த மாதம் வேலையை ஆரம்பிக்க முடியுமா?",
  },
  "Not a customer": {
    name: "Suresh", phone: "90000 00004",
    message: "Sir, we are plywood and laminate dealers. Best wholesale rate for interior companies. Please share your purchase manager number.",
  },
};
const PAGE_SIZE = 20;
const TOKEN_KEY = "lead-dashboard-token";
// Null when the server has no Google sign-in; the page then asks for the token.
let googleClientId = null;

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
      headers: {
        "Content-Type": "application/json",
        ...(googleClientId ? {} : { "X-API-Key": sessionStorage.getItem(TOKEN_KEY) ?? "" }),
      },
    });
  } catch {
    throw new Error("Could not reach the server. Check your connection and try again.");
  }
  if (response.status === 401) {
    showSignIn(googleClientId
      ? "Your session has ended. Sign in again."
      : "That token was not accepted. Check it and try again.");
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

function showSignIn(message = "") {
  sessionStorage.removeItem(TOKEN_KEY);
  $("app").hidden = true;
  $("sign-in").hidden = false;
  $("google-sign-in").hidden = !googleClientId;
  $("sign-in-form").hidden = Boolean(googleClientId);
  $("sign-in-error").textContent = message;
  $("result").hidden = true;
  $("classify-form").reset();
  if (googleClientId) showGoogleButton();
  else $("token").focus();
}

function showGoogleButton() {
  if (document.getElementById("google-script")) return;
  const script = el("script");
  script.id = "google-script";
  script.src = "https://accounts.google.com/gsi/client";
  script.addEventListener("load", () => {
    google.accounts.id.initialize({ client_id: googleClientId, callback: signInWithGoogle });
    google.accounts.id.renderButton($("google-button"), { theme: "outline", size: "large", text: "signin_with" });
  });
  script.addEventListener("error", () => {
    script.remove();
    $("sign-in-error").textContent = "Could not load Google sign-in. Check your connection and reload the page.";
  });
  document.head.append(script);
}

async function signInWithGoogle({ credential }) {
  $("sign-in-error").textContent = "";
  try {
    const response = await fetch("/auth/google", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ credential }),
    });
    const body = await response.json();
    if (!response.ok) throw new Error(body.detail);
    $("signed-in-as").textContent = body.email;
    showApp();
  } catch (error) {
    $("sign-in-error").textContent = `Could not sign in: ${error.message}.`;
  }
}

async function signOut() {
  if (googleClientId) {
    try {
      const response = await fetch("/auth/sign-out", { method: "POST" });
      if (!response.ok) throw new Error();
    } catch {
      $("load-error").textContent = "Could not sign out. Check your connection and try again.";
      return;
    }
  }
  showSignIn();
}

async function start() {
  let session;
  try {
    const response = await fetch("/auth/session");
    if (!response.ok) throw new Error();
    session = await response.json();
  } catch {
    $("sign-in").hidden = false;
    $("sign-in-error").textContent = "Could not reach the server. Reload the page to try again.";
    return;
  }
  googleClientId = session.google_client_id;
  $("signed-in-as").textContent = session.email ?? "";
  if (session.email || (!googleClientId && sessionStorage.getItem(TOKEN_KEY))) showApp();
  else showSignIn();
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
    tile("Active leads", count(stats.leads), `${count(stats.classifications)} enquiries sorted`),
    tile("Hot leads", count(hot), `${share}% of active leads`),
    tile("Median response time", seconds(stats.latency_p50_ms), `95th percentile ${seconds(stats.latency_p95_ms)}`),
    tile(
      "Tokens per enquiry",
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
    chart.replaceChildren(el("p", "empty", "No enquiries in this period. Sort one to get started."));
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
    "aria-label": `${count(all)} enquiries sorted over ${days.length} days, at most ${count(max)} in a day. Use the arrow keys to read each day.`,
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

function facts(details) {
  return Object.entries(DETAILS).filter(([key]) => details?.[key]).map(([key, name]) => [name, details[key]]);
}

function leadRow(lead) {
  const latest = lead.latest_classification;
  const active = latest && latest.created_at > lead.created_at ? latest.created_at : lead.created_at;
  const contact = [lead.name, lead.phone, lead.email, lead.company].filter(Boolean);
  const who = el("td", "", el("div", "main", contact[0] ?? "No contact given"));
  for (const line of contact.slice(1)) who.append(el("div", "hint", line));

  const enquiry = el("td", "enquiry");
  if (latest?.enquiry) enquiry.append(el("div", "clamp", latest.enquiry));
  const known = facts(latest?.details).map(([, value]) => value);
  if (known.length) enquiry.append(el("div", "hint", known.join(" · ")));
  if (!enquiry.childNodes.length) enquiry.append("–");
  return el("tr", "",
    who,
    el("td", "", latest ? labelTag(latest.label) : "Not sorted"),
    enquiry,
    el("td", "", lead.source ?? "–"),
    el("td", "", dateTime.format(new Date(active))),
    el("td", "num", seconds(latest?.latency_ms)),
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

function copyButton(text) {
  const button = el("button", "", "Copy reply");
  button.type = "button";
  button.addEventListener("click", async () => {
    try {
      await navigator.clipboard.writeText(text);
      button.textContent = "Copied";
    } catch {
      button.textContent = "Could not copy";
    }
    setTimeout(() => { button.textContent = "Copy reply"; }, 2000);
  });
  return button;
}

function renderResult(result) {
  const known = facts(result.details);
  const parts = [
    el("p", "", labelTag(result.classification), ` with ${Math.round(result.confidence * 100)}% confidence`),
    el("p", "", result.reasoning),
  ];
  if (known.length) {
    const list = el("dl", "facts");
    for (const [name, value] of known) list.append(el("dt", "", name), el("dd", "", value));
    parts.push(list);
  }
  parts.push(
    el("h3", "", "Draft reply"),
    el("p", "reply", result.response),
    el("div", "", copyButton(result.response)),
    el("p", "hint", "Nothing is sent. Check the draft before you use it."),
  );
  if (!result.lead_id) {
    parts.push(el("p", "error", "This enquiry was not saved. Check the server's database connection."));
  }
  $("result").replaceChildren(...parts);
  $("result").hidden = false;
}

async function classify(event) {
  event.preventDefault();
  const form = event.currentTarget;
  const button = form.querySelector("button[type=submit]");
  const lead = { source: "dashboard" };
  for (const [key, value] of new FormData(form)) if (value.trim()) lead[key] = value.trim();

  $("classify-error").textContent = "";
  $("result").hidden = true;
  button.disabled = true;
  button.textContent = "Sorting…";
  try {
    renderResult(await api("/classify-lead", { method: "POST", body: JSON.stringify(lead) }));
    form.reset();
    state.offset = 0;
    loadAll();
  } catch (error) {
    report("classify-error", error);
  } finally {
    button.disabled = false;
    button.textContent = "Sort and draft a reply";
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
$("sign-out").addEventListener("click", signOut);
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
$("examples").append(...Object.entries(EXAMPLES).map(([title, example]) => {
  const button = el("button", "", title);
  button.type = "button";
  button.addEventListener("click", () => {
    $("classify-form").reset();
    for (const [field, value] of Object.entries(example)) $(field).value = value;
    $("message").focus();
  });
  return button;
}));
new ResizeObserver(drawChart).observe($("chart"));

start();
