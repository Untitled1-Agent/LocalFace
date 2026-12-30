"use strict";
const $ = (id) => document.getElementById(id);
const el = (tag, text = "", cls = "") => {
  const n = document.createElement(tag);
  n.textContent = text;
  n.className = cls;
  return n;
};
function svg(parent, name, attrs) {
  const node = document.createElementNS("http://www.w3.org/2000/svg", name);
  Object.entries(attrs).forEach(([k, v]) => node.setAttribute(k, v));
  parent.append(node);
  return node;
}
const fmt = new Intl.NumberFormat();
function size(n) {
  if (!Number.isFinite(n)) return "—";
  let i = 0;
  while (n >= 1024 && i < 5) {
    n /= 1024;
    i++;
  }
  return (
    n.toLocaleString(undefined, { maximumFractionDigits: n >= 100 ? 0 : 1 }) +
    " " +
    ["B", "KiB", "MiB", "GiB", "TiB", "PiB"][i]
  );
}
const pct = (f) => Math.max(0, Math.min(100, f * 100)) + "%";
const date = (t, year = false) =>
  new Date(t).toLocaleDateString(undefined, {
    month: "short",
    day: "numeric",
    ...(year ? { year: "numeric" } : {}),
  });
function tag(label, color) {
  const t = el("span", "", "tag"),
    dot = svg(t, "svg", {
      width: 10,
      height: 10,
      class: "dot",
      "aria-hidden": "true",
    });
  svg(dot, "circle", { cx: 5, cy: 5, r: 5, fill: color });
  t.append(label);
  return t;
}
const groups = [
  ["Text", "#155f4c"],
  ["LoRAs", "#99d66c"],
  ["Image", "#669dea"],
  ["Video", "#a88add"],
  ["Audio", "#f6aa6a"],
  ["Runtimes", "#37b4a1"],
  ["Other", "#acbbb4"],
];
function category(row) {
  return (
    {
      language: "Text",
      text: "Text",
      chat: "Text",
      llm: "Text",
      adapter: "LoRAs",
      lora: "LoRAs",
      image: "Image",
      video: "Video",
      audio: "Audio",
      tts: "Audio",
      stt: "Audio",
      runtime: "Runtimes",
    }[row.kind] || "Other"
  );
}
let state,
  days = 7,
  page = 0,
  request = 0,
  scope = "mac",
  host;
const pageSize = 10;
function terrain() {
  const g = $("terrain");
  for (let i = 0; i < 42; i++) {
    const path = [];
    for (let x = 0; x <= 770; x += 5) {
      const y =
        65 +
        i * 4.4 +
        Math.sin(x / 79 + i * 0.065) * 49 -
        Math.cos(x / 53 + i * 0.09) * 48 -
        60 * Math.exp(-(((x - 645) / 110) ** 2));
      path.push((x ? "L" : "M") + x + "," + y.toFixed(1));
    }
    svg(g, "path", {
      d: path.join(" "),
      stroke: "#baf390",
      "stroke-width": 0.9,
      fill: "none",
      opacity: 0.18 + i * 0.003,
    });
  }
}
function storage() {
  const { disk, rows } = state,
    free = disk.free,
    total = disk.total;
  const used = total - free,
    lib = rows.reduce((s, r) => s + r.size, 0);
  $("drive").textContent =
    state.scope === "mac" ? "Mac storage" : "NAS storage";
  $("pressure").textContent = Math.round((100 * used) / total) + "% used";
  $("pressure").classList.toggle("low", free / total < 0.1);
  $("free").textContent = size(free);
  $("used").textContent = size(used) + " used of " + size(total);
  const meter = $("meter"),
    legend = $("breakdown");
  meter.replaceChildren();
  legend.replaceChildren();
  let offset = 0;
  const parts =
    lib <= used
      ? [
          ["Library", lib, "#bcf284"],
          ["Other used", used - lib, "#5cbea3"],
        ]
      : [["Used", used, "#5cbea3"]];
  for (const [label, n, color] of parts) {
    svg(meter, "rect", {
      x: pct(offset / total),
      width: pct(n / total),
      height: 10,
      fill: color,
    });
    legend.append(tag(label + " " + size(n), color));
    offset += n;
  }
  legend.append(tag("Free " + size(free), "#56776b"));
}
function mix() {
  const ring = $("ring"),
    legend = $("legend"),
    select = $("category"),
    selected = select.value;
  ring.replaceChildren();
  legend.replaceChildren();
  select.replaceChildren(new Option("All types", ""));
  const count = state.rows.length;
  $("entries").textContent = fmt.format(count);
  svg(ring, "circle", {
    cx: 70,
    cy: 70,
    r: 60,
    fill: "none",
    stroke: "#e9efea",
    "stroke-width": 15,
  });
  let offset = 0;
  for (const [name, color] of groups) {
    const n = state.rows.filter((r) => category(r) === name).length;
    if (!n) continue;
    const length = (n / count) * 100;
    svg(ring, "circle", {
      cx: 70,
      cy: 70,
      r: 60,
      pathLength: 100,
      fill: "none",
      transform: "rotate(-90 70 70)",
      stroke: color,
      "stroke-width": 15,
      "stroke-dasharray":
        (length === 100 ? 100 : Math.max(length - 0.6, length * 0.7)) + " 100",
      "stroke-dashoffset": -offset,
    });
    offset += length;
    const b = el("button", "", "legendItem");
    b.append(tag(name, color), el("b", fmt.format(n)));
    b.title = "Show " + name;
    b.onclick = () => {
      select.value = name;
      $("query").value = "";
      filter();
      $("inventory").scrollIntoView();
      select.focus({ preventScroll: true });
    };
    legend.append(b);
    select.add(new Option(name, name));
  }
  if ([...select.options].some((o) => o.value === selected))
    select.value = selected;
}
function signals() {
  const box = $("signals"),
    mac = state.scope === "mac";
  $("systemTitle").textContent = mac ? "Studio status" : "Library status";
  box.replaceChildren();
  const add = (name, value) => {
    const div = el("div", "", "signal");
    div.append(el("span", name), el("b", value));
    box.append(div);
  };
  const transfer =
    {
      idle: "Idle",
      complete: "Complete",
      downloading: "Downloading",
      uploading: "Uploading",
      error: "Needs attention",
      starting: "Starting",
    }[state.transfer] || state.transfer;
  if (mac) {
    add(
      "Queue",
      (state.paused ? "Paused" : state.running ? "Running" : "Idle") +
        " · " +
        state.waiting +
        " waiting",
    );
    add(
      "Available memory",
      state.memory.total
        ? size(state.memory.available) + " of " + size(state.memory.total)
        : "Unavailable",
    );
    add("Saved image & video runs", size(state.outputs));
    add("NAS connection", state.online ? "Connected" : "Offline");
  } else {
    add(
      "Library files",
      fmt.format(state.rows.reduce((s, r) => s + r.files, 0)),
    );
    add("Library size", size(state.rows.reduce((s, r) => s + r.size, 0)));
    add(
      "Examples on disk",
      state.examples
        ? fmt.format(state.saved) + " of " + fmt.format(state.examples)
        : "None listed",
    );
    add("Runtime updates", state.checking ? "Checking" : "Idle");
  }
  add("Transfers", transfer);
}
function chart() {
  const mac = state.scope === "mac",
    plot = $("plot"),
    axis = $("axis");
  $("activityTitle").textContent = mac
    ? "Generation activity"
    : "Library activity";
  plot.replaceChildren();
  axis.replaceChildren();
  for (const b of $("periods").children)
    b.setAttribute("aria-pressed", Number(b.dataset.days) === days);
  const now = new Date(),
    key = (d) => [d.getFullYear(), d.getMonth(), d.getDate()].join("-");
  const buckets = Array.from({ length: days }, (_, i) => ({
    date: new Date(
      now.getFullYear(),
      now.getMonth(),
      now.getDate() + 1 + i - days,
    ),
    a: 0,
    b: 0,
  }));
  const lookup = new Map(buckets.map((d) => [key(d.date), d]));
  const events = mac
    ? state.events
    : state.rows.map((r) => [r.time, r.kind, 1]);
  for (const [time, type, n] of events) {
    const bucket = lookup.get(key(new Date(time * 1000)));
    if (bucket)
      bucket[
        mac ? (type === "video" ? "b" : "a") : type === "adapter" ? "b" : "a"
      ] += n;
  }
  const total = (field) => buckets.reduce((s, d) => s + d[field], 0),
    a = total("a"),
    b = total("b"),
    max = Math.max(1, ...buckets.map((d) => d.a + d.b));
  const label = (x, y) =>
    mac
      ? x + " images · " + y + " videos"
      : x + " other items · " + y + " LoRAs";
  $("sum").textContent = fmt.format(a + b) + " " + (mac ? "outputs" : "items");
  $("split").replaceChildren(
    tag(fmt.format(a) + (mac ? " images" : " other items"), "#1b785f"),
    tag(fmt.format(b) + (mac ? " videos" : " LoRAs"), "#a1d970"),
  );
  const tip = mac
    ? "Saved outputs by day, including batches."
    : "Current items by last file modification date.";
  $("detail").textContent = a + b ? tip : "No activity in this period.";
  buckets.forEach((d, i) => {
    const button = el("button"),
      title = date(d.date, true) + " · " + label(d.a, d.b);
    button.setAttribute("aria-label", title);
    button.title = title;
    button.tabIndex = i === days - 1 ? 0 : -1;
    button.onfocus =
      button.onmouseenter =
      button.onclick =
        () => {
          $("detail").textContent = title;
        };
    button.onkeydown = (e) => {
      const delta = { ArrowLeft: -1, ArrowRight: 1 }[e.key];
      if (delta) {
        e.preventDefault();
        plot.children[i + delta]?.focus();
      }
    };
    const bar = svg(button, "svg", {
      viewBox: "0 0 10 100",
      preserveAspectRatio: "none",
      "aria-hidden": "true",
    });
    let bottom = 100;
    for (const [n, c] of [
      [d.a, "#1b785f"],
      [d.b, "#a1d970"],
    ]) {
      if (!n) continue;
      const h = (100 * n) / max;
      bottom -= h;
      svg(bar, "rect", { x: 0, y: bottom, width: 10, height: h, fill: c });
    }
    if (bottom === 100)
      svg(bar, "rect", { x: 0, y: 98, width: 10, height: 2, fill: "#cfdcd5" });
    plot.append(button);
  });
  axis.classList.toggle("week", days === 7);
  if (days === 7) {
    for (const bucket of buckets)
      axis.append(el("span", bucket.date.toLocaleDateString(undefined, { weekday: "short" })));
    return;
  }
  for (const k of [0, 1, 2, 3, 4])
    axis.append(
      el("span", date(buckets[Math.round(((days - 1) * k) / 4)].date)),
    );
}
function list() {
  const q = $("query").value.toLowerCase().trim(),
    type = $("category").value,
    order = $("order").value;
  const rows = state.rows.filter(
    (r) =>
      (!type || category(r) === type) &&
      (r.name + " " + r.id).toLowerCase().includes(q),
  );
  rows.sort((a, b) =>
    order === "name"
      ? a.name.localeCompare(b.name)
      : b[order] - a[order] || a.name.localeCompare(b.name),
  );
  const start = page * pageSize,
    box = $("list");
  box.replaceChildren();
  for (const r of rows.slice(start, start + pageSize)) {
    const line = el("div", "", "record"),
      name = el("div");
    name.append(
      el("strong", r.name),
      el(
        "small",
        [
          r.name !== r.id ? r.id : "",
          r.installed
            ? "Installed"
            : r.files + " file" + (r.files === 1 ? "" : "s"),
        ]
          .filter(Boolean)
          .join(" · "),
      ),
    );
    line.append(
      name,
      tag(category(r), groups.find((g) => g[0] === category(r))[1]),
      el("span", r.time ? date(r.time * 1000, true) : "—"),
      el("strong", r.size ? size(r.size) : r.shared ? "Shared" : "—"),
    );
    box.append(line);
  }
  $("range").textContent = rows.length
    ? start +
      1 +
      "–" +
      Math.min(start + pageSize, rows.length) +
      " of " +
      fmt.format(rows.length)
    : "No matching items";
  $("prev").disabled = !page;
  $("next").disabled = start + pageSize >= rows.length;
}
function filter() {
  page = 0;
  list();
}
async function refresh() {
  const id = ++request;
  $("reload").disabled = true;
  $("status").textContent = "Updating…";
  try {
    const res = await fetch(
      host === "mac" && scope === "nas"
        ? "/api/dashboard-nas"
        : "/api/dashboard",
      { cache: "no-store" },
    );
    const data = await res.json();
    if (id !== request) return;
    if (!res.ok || !Array.isArray(data.rows))
      throw Error(data.error || "Dashboard unavailable.");
    state = data;
    scope = data.scope;
    host ||= scope;
    if (!data.disk?.total) throw Error("Disk size unavailable.");
    $("locations").hidden = host !== "mac";
    $("back").textContent = host === "mac" ? "Open Studio ↗" : "Open library ↗";
    $("status").textContent =
      (scope === "mac" ? "This Mac" : "NAS library") +
      " · Updated " +
      new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
    $("libraryTitle").textContent =
      scope === "mac" ? "On this Mac" : "On the NAS";
    $("dateLabel").textContent = scope === "mac" ? "Cached" : "Modified";
    $("caption").textContent =
      scope === "mac"
        ? "Library sizes count verified cached files once per hard link. Extracted runtimes and saved generations also use disk space."
        : "Library sizes are the sum of catalog files. Free space is reported by the NAS share.";
    storage();
    mix();
    chart();
    signals();
    filter();
    $("panels").hidden = false;
    $("error").hidden = true;
  } catch (e) {
    if (id === request) {
      $("panels").hidden = true;
      $("status").textContent = "Couldn’t refresh";
      $("error").textContent = e.message;
      $("error").hidden = false;
    }
  } finally {
    if (id === request) $("reload").disabled = false;
  }
}
$("locations").onclick = (e) => {
  const location = e.target.dataset.loc;
  if (!location) return;
  scope = location;
  for (const b of $("locations").children)
    b.setAttribute("aria-pressed", b.dataset.loc === scope);
  $("query").value = "";
  $("category").value = "";
  refresh();
};
$("periods").onclick = (e) => {
  if (e.target.dataset.days) {
    days = Number(e.target.dataset.days);
    chart();
  }
};
$("reload").onclick = refresh;
$("query").oninput = $("order").onchange = $("category").onchange = filter;
$("prev").onclick = () => {
  page--;
  list();
};
$("next").onclick = () => {
  page++;
  list();
};
document.addEventListener("visibilitychange", () => {
  if (document.visibilityState === "visible" && !state) refresh();
});
terrain();
refresh();
