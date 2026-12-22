const { summary, models } = JSON.parse(document.getElementById("data").textContent);
const MIB = 1024 * 1024;
const byId = (id) => document.getElementById(id);
const FILTERS = [["scenario", "Workload"], ["concurrency", "Concurrency"], ["dataset", "Dataset (posts)"], ["arm", "Revision"]];
const STATUS_TONE = { VALID: "good", IMPROVEMENT: "good", REGRESSION: "bad", FAILED: "bad", INVALID: "bad", TIMEOUT: "bad", UNSTABLE: "warn", UNSUPPORTED: "warn", INSUFFICIENT_DATA: "warn" };
const selected = {};

const matches = (tags) => FILTERS.every(([key]) => !selected[key] || String(tags[key]) === selected[key]);
const words = (text) => String(text).replaceAll("_", " ").toLowerCase();
const median = (metric) => (metric && isNumber(metric.median) ? metric.median : null);
const scaled = (value, factor) => (isNumber(value) ? value / factor : null);

function buildFilters() {
  const form = byId("filters");
  form.addEventListener("submit", (event) => event.preventDefault());
  for (const [key, title] of FILTERS) {
    const values = [...new Set(summary.trials.map((trial) => trial[key]).filter((value) => value !== null && value !== undefined))];
    if (key === "arm" && !values.length) continue;
    if (values.every(isNumber)) values.sort((a, b) => a - b);
    const wrapper = element("label", {}, title), select = element("select", { name: key });
    select.append(element("option", { value: "" }, "All"));
    for (const value of values) select.append(element("option", { value }, isNumber(value) ? value.toLocaleString("en-US") : value));
    select.addEventListener("change", () => { selected[key] = select.value; renderResults(); });
    wrapper.append(select);
    form.append(wrapper);
  }
}

function tile(title, value, note) {
  const node = element("div", { class: "kpi" });
  node.append(element("div", { class: "label" }, title), element("div", { class: "value" }, value), element("div", { class: "note" }, note));
  return node;
}

function extreme(cells, metric, pick) {
  const measured = cells.filter((cell) => median(cell.metrics[metric]) !== null);
  if (!measured.length) return null;
  const cell = measured.reduce((best, item) => (pick(median(item.metrics[metric]), median(best.metrics[metric])) ? item : best));
  return { value: median(cell.metrics[metric]), name: [cell.scenario, `c${cell.concurrency}`, cell.arm].filter(Boolean).join(" · ") };
}

function renderKpis(trials, cells) {
  const total = (field) => trials.reduce((sum, trial) => sum + (isNumber(trial[field]) ? trial[field] : 0), 0);
  const greater = (a, b) => a > b;
  const best = extreme(cells.filter((cell) => cell.throughput_kind !== "offered_bound"), "throughput", greater), slow = extreme(cells, "p95_us", greater), cost = extreme(cells, "cpu_us_per_valid_op", greater);
  const show = (item, factor, unit) => (item ? `${formatNumber(item.value / factor)} ${unit}` : "Not measured");
  const valid = trials.filter((trial) => trial.status === "VALID").length;
  byId("kpis").replaceChildren(
    tile("Valid trials", `${valid} of ${trials.length}`, valid === trials.length ? "Every trial passed its checks" : "See the trial table for reasons"),
    tile("Valid operations", formatNumber(total("valid_ops")), `${formatNumber(total("failed_ops"))} failed or incorrect`),
    tile("Highest median throughput", show(best, 1, "ops/s"), best ? best.name : ""),
    tile("Slowest median p95", show(slow, 1000, "ms"), slow ? slow.name : ""),
    tile("Highest CPU per operation", show(cost, 1, "µs"), cost ? cost.name : "Ruxbase and PostgreSQL"));
}

const column = (title, read, options = {}) => ({ title, read, ...options });

function cellNode(spec, row) {
  const value = spec.read(row);
  const node = element("td", { class: spec.wrap ? "wrap" : spec.text ? "" : "num" });
  if (spec.status) node.append(element("span", { class: `status ${STATUS_TONE[value] || ""}` }, words(value)));
  else if (spec.text) node.textContent = value === null || value === undefined || value === "" ? "–" : String(value);
  else node.textContent = isNumber(value) ? (spec.signed && value > 0 ? "+" : "") + formatNumber(value) + (spec.suffix || "") : "Not measured";
  return node;
}

function compareValues(a, b) {
  if (isNumber(a) && isNumber(b)) return a - b;
  if (isNumber(a) !== isNumber(b)) return isNumber(a) ? -1 : 1;
  return String(a ?? "").localeCompare(String(b ?? ""));
}

function renderTable(holder, columns, rows, sortable = true) {
  const state = holder.sortState || { index: -1, direction: 1 };
  holder.sortState = state;
  const ordered = state.index < 0 ? rows : [...rows].sort((a, b) => state.direction * compareValues(columns[state.index].read(a), columns[state.index].read(b)));
  const table = element("table"), head = element("tr"), body = element("tbody");
  columns.forEach((spec, index) => {
    const th = element("th", { scope: "col", class: spec.text ? "" : "num" });
    if (sortable) {
      const button = element("button", { type: "button" }, spec.title);
      button.addEventListener("click", () => {
        holder.sortState = { index, direction: state.index === index ? -state.direction : 1 };
        renderTable(holder, columns, rows);
        holder.querySelectorAll("th button")[index].focus();
      });
      th.append(button);
      if (state.index === index) th.setAttribute("aria-sort", state.direction > 0 ? "ascending" : "descending");
    } else th.textContent = spec.title;
    head.append(th);
  });
  for (const row of ordered) {
    const line = element("tr");
    line.append(...columns.map((spec) => cellNode(spec, row)));
    body.append(line);
  }
  const thead = element("thead"), scroll = element("div", { class: "scroll", tabindex: "0", role: "region", "aria-label": "Table, scrolls sideways" });
  thead.append(head);
  table.append(thead, body);
  scroll.append(table);
  holder.replaceChildren(rows.length ? scroll : element("p", { class: "empty" }, "No results match these filters."));
}

const hasArms = summary.trials.some((trial) => trial.arm);
const IDENTITY = [column("Workload", (r) => r.scenario, { text: true }), column("Concurrency", (r) => r.concurrency)];
const ARM = hasArms ? [column("Revision", (r) => r.arm, { text: true })] : [];
const yesNo = (value) => (typeof value === "boolean" ? (value ? "Yes" : "No") : "Not recorded");
const THROUGHPUT_KIND = column("Throughput bound", (r) => ({ offered_bound: "Offered rate", closed_loop: "Closed loop" })[r.throughput_kind] || "Not measured", { text: true });
const metric = (name, factor = 1) => (r) => scaled(median(r.metrics[name]), factor);
const CELL_COLUMNS = [...IDENTITY, ...ARM, column("Valid trials", (r) => `${r.valid_trials} of ${r.trials}`, { text: true }),
  column("Of these restored", (r) => r.restored_trials),
  column("Throughput (ops/s)", metric("throughput")), THROUGHPUT_KIND, column("Spread (%)", (r) => r.metrics.throughput.spread_pct),
  column("p50 (ms)", metric("p50_us", 1000)), column("p95 (ms)", metric("p95_us", 1000)), column("p99 (ms)", metric("p99_us", 1000)), column("p99 samples (fewest)", (r) => r.metrics.latency_count.min),
  column("CPU per op (µs)", metric("cpu_us_per_valid_op")), column("Ruxbase memory (MiB)", metric("app_memory_bytes", MIB)),
  column("PostgreSQL memory (MiB)", metric("postgres_memory_bytes", MIB))];
const TRIAL_COLUMNS = [column("Trial", (r) => r.trial_id, { text: true }), ...IDENTITY, ...ARM, column("Repetition", (r) => r.repetition),
  column("Status", (r) => r.status, { text: true, status: true }),
  column("Restored database", (r) => yesNo(r.restored), { text: true }), column("Warm-up", (r) => (r.warmup ? words(r.warmup) : "Not recorded"), { text: true }),
  column("Throughput (ops/s)", (r) => r.throughput), THROUGHPUT_KIND,
  column("p50 (ms)", (r) => scaled(r.p50_us, 1000)), column("p95 (ms)", (r) => scaled(r.p95_us, 1000)), column("p99 (ms)", (r) => scaled(r.p99_us, 1000)), column("p99 samples", (r) => r.latency_count),
  column("Valid operations", (r) => r.valid_ops), column("Failed or incorrect", (r) => r.failed_ops),
  column("Sampling padding (s)", (r) => scaled(r.sampling_padding_ms, 1000)),
  column("Generator saturated", (r) => (typeof r.generator_saturated === "boolean" ? (r.generator_saturated ? "Yes" : "No") : "Not measured"), { text: true }),
  column("Reasons", (r) => r.reasons, { text: true, wrap: true })];
const change = (name) => (r) => r.metrics[name].change_pct;
const COMPARISON_COLUMNS = [...IDENTITY, column("Verdict", (r) => r.verdict, { text: true, status: true }), column("Valid pairs", (r) => r.valid_pairs),
  column("Every pair within thresholds", (r) => (Object.values(r.metrics).every((m) => m.within_threshold) ? "Yes" : "No"), { text: true }),
  column("Baseline (ops/s)", (r) => median(r.metrics.throughput.baseline)), column("Candidate (ops/s)", (r) => median(r.metrics.throughput.candidate)),
  ...[["Throughput", "throughput"], ["p50", "p50_us"], ["p95", "p95_us"], ["p99", "p99_us"]].map(([title, name]) => column(`${title} change`, change(name), { signed: true, suffix: "%" })),
  column("p99 samples (fewest)", (r) => r.latency_samples),
  column("CPU per op change", (r) => r.resources.cpu_us_per_valid_op.change_pct, { signed: true, suffix: "%" }),
  column("Ruxbase memory change (MiB)", (r) => scaled(r.resources.app_memory_bytes.change_absolute, MIB), { signed: true }),
  column("Correct", (r) => (r.correct ? "Yes" : "No"), { text: true }), column("Confounders", (r) => r.confounders.join("; "), { text: true, wrap: true })];

function buildCharts() {
  for (const model of models) {
    const card = element("article", { class: "chart" }), legend = element("div", { class: "legend" });
    card.append(element("h3", {}, `${model.title} (${model.unit})`), element("p", {}, model.description));
    if (model.series.length > 1) {
      for (const series of model.series) {
        const item = element("span");
        item.append(element("i", { class: `key f-${series.color}` }), document.createTextNode(series.label));
        legend.append(item);
      }
      card.append(legend);
    }
    const plot = element("div", { class: "plot" }), details = element("details"), table = element("div");
    details.append(element("summary", {}, "Data table"), table);
    card.append(plot, details);
    byId("charts").append(card);
    model.view = { plot, table, details };
  }
}

function renderCharts() {
  for (const model of models) {
    const marks = model.marks.filter((mark) => matches(mark.tags));
    model.view.details.hidden = !marks.length;
    if (!marks.length) {
      model.view.plot.replaceChildren(element("p", { class: "empty" }, model.marks.length ? "No results match these filters." : "Not measured in this run."));
      continue;
    }
    drawChart(model.view.plot, model, marks);
    renderTable(model.view.table, [column("Group", (m) => (m.x ? `${m.group} · c${m.x}` : m.group), { text: true }), column("Series", (m) => seriesOf(model, m).label, { text: true }),
      column(`Median (${model.unit})`, (m) => m.value), column("Lowest", (m) => m.low), column("Highest", (m) => m.high)], marks, false);
  }
}

function renderResults() {
  hideTooltip();
  const trials = summary.trials.filter(matches), cells = summary.cells.filter(matches);
  renderKpis(trials, cells);
  renderCharts();
  renderTable(byId("cells-table"), CELL_COLUMNS, cells);
  renderTable(byId("trials-table"), TRIAL_COLUMNS, trials);
  if (summary.comparison) {
    byId("comparison").hidden = false;
    byId("comparison-statement").textContent = summary.comparison.statement;
    renderTable(byId("comparison-table"), COMPARISON_COLUMNS, summary.comparison.cells.filter((cell) => ["scenario", "concurrency"].every((key) => !selected[key] || String(cell[key]) === selected[key])));
  }
}

function csvField(value) {
  let text = value === null || value === undefined ? "" : String(value);
  if (typeof value !== "number" && /^\s*[=+\-@\t\r]/.test(text)) text = `'${text}`;
  return /[",\n\r]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

function download(name, type, text) {
  const url = URL.createObjectURL(new Blob([text], { type }));
  const link = element("a", { href: url, download: name });
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function exportCsv() {
  const fields = summary.trial_fields;
  const lines = [fields, ...summary.trials.filter(matches).map((trial) => fields.map((field) => trial[field]))];
  download("results-filtered.csv", "text/csv", lines.map((line) => line.map(csvField).join(",")).join("\r\n") + "\r\n");
}

function renderIdentity() {
  const host = summary.environment, list = byId("identity");
  const add = (name, value) => list.append(element("dt", {}, name), element("dd", {}, value === null || value === undefined || value === "" ? "Not recorded" : String(value)));
  add("Run", summary.run_id);
  add("Status", words(summary.status));
  add("Validation", words(summary.validation.status));
  for (const [name, revision] of Object.entries(summary.revisions)) add(`Ruxbase revision (${name})`, revision);
  add("Dataset", `${formatNumber(summary.dataset.posts)} posts, seed ${summary.dataset.seed}`);
  add("CPUs", host.cpus);
  add("Memory", isNumber(host.memory_bytes) ? `${formatNumber(host.memory_bytes / MIB / 1024)} GiB` : null);
  add("Disk", host.disk_type);
  add("Architecture", host.arch ? host.arch + (host.emulated ? " (emulated)" : "") : null);
  add("Kernel", host.kernel_release);
  add("Docker", host.docker_version);
  add("PostgreSQL", host.postgres_version);
  for (const [service, limit] of Object.entries(host.limits || {})) add(`${service} limit`, `${limit.cpus} CPUs, ${formatNumber(limit.memory_bytes / MIB)} MiB${limit.verified ? ", verified" : ", not verified"}`);
  for (const [service, image] of Object.entries(host.images || {})) add(`${service} image`, image);
  add("Measured time", isNumber(summary.timings.measured_seconds) ? `${formatNumber(summary.timings.measured_seconds)} s` : null);
}

byId("subtitle").textContent = `${words(summary.profile)} profile, ${formatNumber(summary.dataset.posts)} posts, ${Object.entries(summary.revisions).map(([name, revision]) => `${name} revision ${String(revision).slice(0, 12)}`).join(", ")}`;
for (const warning of summary.warnings) byId("warnings").append(element("li", {}, warning));
byId("theme").addEventListener("change", (event) => { document.documentElement.dataset.theme = event.target.value; });
byId("export-csv").addEventListener("click", exportCsv);
byId("export-json").addEventListener("click", () => download("summary.json", "application/json", JSON.stringify(summary, null, 2)));
buildFilters();
buildCharts();
renderIdentity();
renderResults();
let resizeTimer;
window.addEventListener("resize", () => { clearTimeout(resizeTimer); resizeTimer = setTimeout(renderCharts, 120); });
