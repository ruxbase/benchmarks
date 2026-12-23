"use strict";
const SVG_NS = "http://www.w3.org/2000/svg";
const BAR = 12, GAP = 2, GROUP_PAD = 12, TOP = 8, AXIS_BAND = 26, MAX_LABEL = 44, CHAR = 6.6;

const isNumber = (value) => typeof value === "number" && Number.isFinite(value);

function formatNumber(value) {
  if (!isNumber(value)) return "Not measured";
  const size = Math.abs(value);
  if (size >= 1e6) return `${(value / 1e6).toLocaleString("en-US", { maximumFractionDigits: 1 })}M`;
  if (size >= 1e4) return `${(value / 1e3).toLocaleString("en-US", { maximumFractionDigits: 1 })}K`;
  if (size >= 100) return value.toLocaleString("en-US", { maximumFractionDigits: 0 });
  return String(Number(value.toPrecision(3)));
}

function element(name, attributes = {}, text) {
  const node = document.createElement(name);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

function shape(name, attributes, text) {
  const node = document.createElementNS(SVG_NS, name);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

const label = (x, y, text, anchor = "start", css = "") => shape("text", { x, y, "text-anchor": anchor, class: css }, text);
const segment = (x1, y1, x2, y2, css) => shape("line", { x1, y1, x2, y2, class: css });
const shorten = (text, limit) => (text.length <= limit ? text : `${text.slice(0, limit - 1)}…`);

function niceTicks(high, count = 4) {
  if (!high) return [0, 1];
  const raw = high / count;
  const magnitude = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * magnitude).find((s) => s >= raw * 0.999);
  return Array.from({ length: Math.ceil(high / step - 1e-9) + 1 }, (_, i) => i * step);
}

function groupMarks(marks) {
  const groups = new Map();
  for (const mark of marks) groups.set(mark.group, [...(groups.get(mark.group) || []), mark]);
  return groups;
}

function gutterFor(groups, width) {
  const longest = Math.max(...[...groups.keys()].map((name) => name.length));
  return Math.min(Math.min(longest, MAX_LABEL) * CHAR + 20, width * (width < 480 ? 0.6 : 0.42));
}

function drawAxis(svg, ticks, position, bottom, suffix) {
  for (const tick of ticks) {
    svg.append(segment(position(tick), TOP, position(tick), bottom, "grid"),
      label(position(tick), bottom + 16, formatNumber(tick) + suffix, "middle"));
  }
}

function addHit(svg, box, model, group, marks) {
  const describe = marks.map((mark) => `${seriesOf(model, mark).label} ${formatNumber(mark.value)} ${model.unit}`).join(", ");
  const hit = shape("rect", { ...box, class: "hit", tabindex: "0", role: "img", "aria-label": `${group}: ${describe}` });
  const show = () => showTooltip(hit, model, group, marks);
  hit.addEventListener("pointerenter", show);
  hit.addEventListener("focus", show);
  hit.addEventListener("pointerleave", hideTooltip);
  hit.addEventListener("blur", hideTooltip);
  svg.append(hit);
}

const seriesOf = (model, mark) => model.series.find((item) => item.key === mark.series);

function showTooltip(anchor, model, group, marks) {
  const tip = document.getElementById("tooltip");
  tip.replaceChildren(element("div", { class: "dim" }, group));
  for (const mark of marks) {
    const series = seriesOf(model, mark);
    const row = element("div", { class: "row" });
    row.append(element("span", { class: `stroke f-${series.color}` }),
      element("strong", {}, `${formatNumber(mark.value)} ${model.unit}`), element("span", { class: "dim" }, series.label));
    tip.append(row);
    if (mark.n > 1) tip.append(element("div", { class: "dim" }, `Range ${formatNumber(mark.low)} to ${formatNumber(mark.high)}, ${mark.n} repetitions`));
    if (mark.note) tip.append(element("div", { class: "dim" }, mark.note.replaceAll("_", " ")));
  }
  tip.hidden = false;
  const box = anchor.getBoundingClientRect(), size = tip.getBoundingClientRect();
  const left = Math.min(Math.max(8, box.left + box.width / 2 - size.width / 2), window.innerWidth - size.width - 8);
  const above = box.top - size.height - 8;
  tip.style.left = `${left}px`;
  tip.style.top = `${above > 8 ? above : Math.min(box.bottom + 8, window.innerHeight - size.height - 8)}px`;
}

function hideTooltip() {
  document.getElementById("tooltip").hidden = true;
}

function barPath(x, y, width) {
  const r = Math.min(4, width);
  return `M${x} ${y}h${width - r}a${r} ${r} 0 0 1 ${r} ${r}v${BAR - 2 * r}a${r} ${r} 0 0 1 ${-r} ${r}h${r - width}z`;
}

function drawBars(svg, model, marks, width) {
  const groups = groupMarks(marks), left = gutterFor(groups, width), right = width - 58;
  const highest = Math.max(...marks.map((mark) => mark.high));
  const ticks = model.unit === "%" ? [0, 50, 100] : niceTicks(highest, width < 480 ? 2 : 4);
  const top = Math.max(ticks[ticks.length - 1], highest);
  const position = (value) => left + (value / top) * (right - left);
  const rows = [...groups].map(([group, own]) => ({ group, own, height: own.length * (BAR + GAP) - GAP + GROUP_PAD }));
  const bottom = TOP + rows.reduce((sum, row) => sum + row.height, 0);
  drawAxis(svg, ticks, position, bottom, model.unit === "%" ? "%" : "");
  let y = TOP;
  for (const { group, own, height } of rows) {
    addHit(svg, { x: 0, y, width, height }, model, group, own);
    svg.append(label(left - 10, y + height / 2 + 4, shorten(group, Math.floor((left - 14) / CHAR)), "end", "ink"));
    own.forEach((mark, index) => {
      const at = y + GROUP_PAD / 2 + index * (BAR + GAP);
      svg.append(shape("path", { d: barPath(left, at, position(mark.value) - left), class: `f-${seriesOf(model, mark).color}`, "pointer-events": "none" }));
      if (mark.high > mark.low) svg.append(segment(position(mark.low), at + BAR / 2, position(mark.high), at + BAR / 2, "range"));
      svg.append(label(position(mark.high) + 6, at + BAR - 2, formatNumber(mark.value), "start", "ink"));
    });
    y += height;
  }
  svg.append(segment(left, TOP, left, bottom, "axis"));
  return bottom + AXIS_BAND;
}

function drawRows(svg, model, marks, width, right, ticks, position, suffix, paint) {
  const groups = groupMarks(marks), left = gutterFor(groups, width);
  const bottom = TOP + groups.size * 26;
  drawAxis(svg, ticks, position, bottom, suffix);
  let y = TOP;
  for (const [group, own] of groups) {
    addHit(svg, { x: 0, y, width, height: 26 }, model, group, own);
    svg.append(label(left - 10, y + 17, shorten(group, Math.floor((left - 14) / CHAR)), "end", "ink"));
    paint(own, y + 13);
    y += 26;
  }
  return bottom + AXIS_BAND;
}

const dot = (x, y, r, color) => shape("circle", { cx: x, cy: y, r, class: `ring f-${color}`, "pointer-events": "none" });

function drawDots(svg, model, marks, width) {
  const counted = width >= 480 && marks.some((mark) => mark.samples);
  const left = gutterFor(groupMarks(marks), width) + 8, right = width - (counted ? 84 : 16);
  const values = marks.map((mark) => mark.value);
  const low = Math.floor(Math.log10(Math.min(...values)));
  const high = Math.max(Math.ceil(Math.log10(Math.max(...values))), low + 1);
  const position = (value) => left + ((Math.log10(value) - low) / (high - low)) * (right - left);
  const ticks = Array.from({ length: high - low + 1 }, (_, i) => 10 ** (low + i));
  return drawRows(svg, model, marks, width, right, ticks, position, "", (own, y) => {
    const ends = own.map((mark) => position(mark.value));
    svg.append(segment(Math.min(...ends), y, Math.max(...ends), y, "axis"));
    for (const mark of [...own].reverse()) svg.append(dot(position(mark.value), y, 5, seriesOf(model, mark).color));
    for (const mark of own) if (counted && mark.samples) svg.append(label(right + 12, y + 4, `n ≥ ${mark.samples.toLocaleString("en-US")}`));
  });
}

function drawDiff(svg, model, marks, width) {
  const left = gutterFor(groupMarks(marks), width) + 8, right = width - 24;
  const ticks = niceTicks(Math.max(...marks.map((mark) => Math.max(Math.abs(mark.low), Math.abs(mark.high)))), 2);
  const extent = ticks[ticks.length - 1];
  const position = (value) => (left + right) / 2 + (value / extent) * ((right - left) / 2);
  const all = [...new Set([...ticks.map((tick) => -tick || 0), ...ticks])].sort((a, b) => a - b);
  const height = drawRows(svg, model, marks, width, right, all, position, "%", ([mark], y) => {
    svg.append(segment(position(mark.low), y, position(mark.high), y, "range"));
    for (const point of mark.points) svg.append(dot(position(point), y, 4.5, "s1"));
  });
  svg.append(segment(position(0), TOP, position(0), height - AXIS_BAND, "rule"));
  return height;
}

function drawLines(svg, model, marks, width) {
  const columns = Math.max(1, Math.floor(width / 230)), step = width / columns;
  const plot = step - 76, tall = 110;
  let bottom = 0;
  [...groupMarks(marks)].forEach(([group, own], index) => {
    const x0 = (index % columns) * step + 48, y0 = 30 + Math.floor(index / columns) * (tall + 62);
    const levels = [...new Set(own.map((mark) => mark.x))].sort((a, b) => a - b);
    const ticks = niceTicks(Math.max(...own.map((mark) => mark.high)), 2), top = ticks[ticks.length - 1];
    const xAt = (mark) => x0 + (levels.length > 1 ? levels.indexOf(mark.x) / (levels.length - 1) : 0.5) * plot;
    const yAt = (value) => y0 + tall - (value / top) * tall;
    svg.append(label(x0, y0 - 12, group, "start", "ink"));
    for (const tick of ticks) svg.append(segment(x0, yAt(tick), x0 + plot, yAt(tick), tick ? "grid" : "axis"), label(x0 - 8, yAt(tick) + 4, formatNumber(tick), "end"));
    for (const level of levels) {
      const x = xAt({ x: level });
      svg.append(label(x, y0 + tall + 18, `c${level}`, "middle"));
      addHit(svg, { x: x - 16, y: y0 - 6, width: 32, height: tall + 12 }, model, `${group} · c${level}`, own.filter((mark) => mark.x === level));
    }
    for (const series of model.series) {
      const line = own.filter((mark) => mark.series === series.key).sort((a, b) => a.x - b.x);
      svg.append(shape("polyline", { points: line.map((mark) => `${xAt(mark)},${yAt(mark.value)}`).join(" "), class: `line l-${series.color}`, "pointer-events": "none" }));
      for (const mark of line) svg.append(segment(xAt(mark), yAt(mark.high), xAt(mark), yAt(mark.low), "range"), dot(xAt(mark), yAt(mark.value), 4, series.color));
    }
    bottom = y0 + tall + 26;
  });
  return bottom;
}

const DRAWERS = { bars: drawBars, dots: drawDots, diff: drawDiff, lines: drawLines };

function drawChart(holder, model, marks) {
  const width = Math.max(holder.clientWidth, 260);
  const svg = shape("svg", { role: "group", "aria-label": `${model.title}. ${model.description}` });
  const height = DRAWERS[model.kind](svg, model, marks, width);
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.setAttribute("height", height);
  holder.replaceChildren(svg);
}
