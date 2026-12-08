"use strict";

const el = (id) => document.getElementById(id);
const drawing = el("drawing");
const refDrawing = el("reference");
const labels = {proportion: "比例剖面", margin: "粗细叶缘", veins: "脉线草图"};
const messages = {empty: "参考库为空", outside: "拒识 · 超出本馆参考范围", ambiguous: "拒识 · 前两类证据过近"};
const modes = {outline: "沿外缘逐点点击，至少 8 点，提交时自动闭合。",
  base: "点选现有外缘点作为叶基。", tip: "点选现有外缘点作为叶尖。",
  midrib: "从叶基开始逐点描中脉，再结束脉线。", branch: "从靠近中脉处开始描侧脉，再结束脉线。"};
const emptySketch = () => ({outline: [], veins: [], base: null, tip: null});
let sketch = emptySketch(), activeCase = null, activeVerdict = null;
let mode = "outline", pending = [], edits = [], candidateIndex = 0, channel = "proportion";
let data = null, busy = false;
// 一笔脉线修订的临时工作区。提交前它只存在于浏览器内存：
// 不写入 activeCase.sketch，也不改变 activeVerdict 指向的旧判读。
let veinEdit = null; // {index: number|null, points: number[][]}
let locateIndex = null; // 在原案卷脉图上定位的改位（脉线数组下标）

async function request(path, payload) {
  const response = await fetch(path, payload === undefined ? {} : {
    method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload),
  });
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || "服务请求失败。");
  return value;
}

function status(value, error = false) {
  el("status").textContent = value;
  el("status").dataset.error = String(error);
}

async function perform(action) {
  if (busy) return;
  busy = true;
  syncControls();
  try { await action(); }
  catch (error) { status(error.message, true); }
  finally { busy = false; syncControls(); }
}

function option(value, title) { return new Option(title, value); }

const veinKindLabel = (kind) => kind === "midrib" ? "中脉" : "侧脉";
function veinBranchOrdinal(veins, index) {
  if (veins[index]?.kind !== "branch") return null;
  return veins.slice(0, index).filter((vein) => vein.kind === "branch").length;
}
function veinLocationText(veins, index) {
  const vein = veins[index];
  if (!vein) return "一笔脉线";
  const ordinal = veinBranchOrdinal(veins, index);
  // 与服务端 change.label 同一套说法：先给脉线总序号，侧脉再给只数侧脉的条号。
  if (vein.kind === "midrib") return "第 " + (index + 1) + " 笔脉线 · 中脉";
  return "第 " + (index + 1) + " 笔脉线 · 侧脉第 " + ((ordinal ?? 0) + 1) + " 条";
}

async function loadLists() {
  data = await request("/api/bootstrap");
  el("ref-count").textContent = data.reference_count + " 张馆内参照";
  el("sample").replaceChildren(option("", "选择合成试片"), ...data.trials.map(item => option(item.id, item.title)));
  el("case-list").replaceChildren(option("", "选择观察稿"),
    ...data.cases.map(item => option(item.id, item.title + " · " + item.runs + " 次判读" + (item.source_id ? " · 改笔稿" : ""))));
  el("case-list").value = activeCase?.id ?? "";
  el("taxon").replaceChildren(option("", "由讲解员选择标本类"),
    ...Object.entries(data.taxa).map(([id, title]) => option(id, title)));
}

function svgElement(svg, kind, attrs) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", kind);
  for (const [name, value] of Object.entries(attrs)) element.setAttribute(name, value);
  svg.append(element);
  return element;
}

function fit(svg, points) {
  if (!points.length) { svg.setAttribute("viewBox", "0 0 640 400"); return; }
  const xs = points.map(p => p[0]), ys = points.map(p => p[1]);
  const x = Math.min(...xs), y = Math.min(...ys), w = Math.max(...xs) - x, h = Math.max(...ys) - y;
  const border = Math.max(w, h, 1) * .09;
  svg.setAttribute("viewBox", [x - border, y - border, w + 2 * border, h + 2 * border].join(" "));
}

function trace(svg, points, color, width, fill = "none", closed = false, extra = {}) {
  if (!points || points.length < 2) return null;
  return svgElement(svg, closed ? "polygon" : "polyline", {
    points: points.map(p => p.join(",")).join(" "), stroke: color, fill,
    "stroke-width": width, "stroke-linejoin": "round", "stroke-linecap": "round",
    "vector-effect": "non-scaling-stroke", ...extra,
  });
}

function pin(svg, point, color, title, radius) {
  if (!point) return;
  const marker = svgElement(svg, "circle", {cx: point[0], cy: point[1], r: radius,
    fill: color, stroke: "#fff", "stroke-width": 1, "vector-effect": "non-scaling-stroke"});
  svgElement(marker, "title", {}).textContent = title;
}

function svgLabel(svg, point, text, color, radius) {
  const label = svgElement(svg, "text", {
    x: point[0], y: point[1], fill: color,
    "font-size": Math.max(9, radius * 3.4), "font-weight": "650",
    "paint-order": "stroke", stroke: "#fbfcf7", "stroke-width": radius * .9,
    "stroke-linejoin": "round",
  });
  label.textContent = text;
}

function renderDrawing(svg, form, proof, editing = false) {
  svg.replaceChildren();
  if (!editing || (svg.dataset.frame !== "fixed")) fit(svg, form.outline);
  const radius = svg.viewBox.baseVal.width / 155;
  trace(svg, form.outline, "#44634d", 1.6, form.outline.length < 8 ? "none" : "#c9dfb8", form.outline.length >= 8);

  const main = svg === drawing;
  // 改笔编辑中的目标笔优先（红色）；其次是从原案卷“定位改位”（琥珀色）；
  // 打开改笔新稿时自动高亮本次修订的那一笔（绿色）。
  const editIndex = main && veinEdit ? veinEdit.index : null;
  const revisedIndex = main && !veinEdit && activeCase?.change &&
      Number.isInteger(activeCase.change.vein_index) ? activeCase.change.vein_index : null;
  const haloIndex = editIndex ?? (locateIndex != null ? locateIndex : revisedIndex);
  const haloColor = editIndex != null ? "#c0392b" : (locateIndex != null ? "#9c642f" : "#2f7d4f");

  for (const [index, vein] of form.veins.entries()) {
    if (main && index === haloIndex && vein.points.length >= 2) {
      trace(svg, vein.points, haloColor, 5.4, "none", false, {opacity: "0.26"});
    }
    const node = trace(svg, vein.points, "#618465", vein.kind === "midrib" ? 1.7 : 1.1);
    if (main && node) {
      node.setAttribute("data-vein-index", String(index));
      node.setAttribute("data-vein-kind", vein.kind);
      node.classList.add("vein-line");
    }
  }
  if (editing) {
    for (const point of form.outline) pin(svg, point, "#5c745e", "", radius * .57);
    trace(svg, pending, "#874d2b", 2);
    if (pending.length) pin(svg, pending.at(-1), "#874d2b", "草稿脉线", radius);
  }
  // 未提交的新笔只作为叠加层绘制，绝不替换 form（即案卷原稿）。
  if (main && veinEdit && veinEdit.index != null) {
    trace(svg, veinEdit.points, "#b3261e", 2.4);
    if (veinEdit.points.length) {
      pin(svg, veinEdit.points[0], "#b3261e", "新笔起点", radius * .9);
      pin(svg, veinEdit.points.at(-1), "#b3261e", "新笔草稿终点", radius);
    }
  }
  if (main && haloIndex != null && form.veins[haloIndex]) {
    const target = form.veins[haloIndex];
    const anchor = target.points[Math.min(1, target.points.length - 1)];
    if (anchor) {
      svgLabel(svg, [anchor[0], anchor[1] - radius * 2.6],
        editIndex != null ? "正在改这一笔"
          : (locateIndex != null ? "改位 · 第 " + (haloIndex + 1) + " 笔" : "本次修订笔"),
        haloColor, radius);
    }
  }
  for (const segment of proof?.sections ?? []) trace(svg, segment, "#9c4e26", 1.8);
  for (const stroke of proof?.strokes ?? []) trace(svg, stroke, "#9c4e26", 2.8);
  pin(svg, form.outline[form.base], "#214d36", "叶基", radius * 1.30);
  pin(svg, form.outline[form.tip], "#a35b2f", "叶尖", radius * 1.30);
}

function renderSketch(proof) {
  renderDrawing(drawing, sketch, proof, !activeCase);
  drawing.dataset.edit = String(!activeCase || Boolean(veinEdit));
  if (veinEdit) {
    const target = veinEdit.index == null ? "请选择要修改的脉线" : veinLocationText(sketch.veins, veinEdit.index);
    el("draw-note").textContent = "改笔编辑中 · " + target +
      "；新笔已点 " + veinEdit.points.length + " 点。未提交前不影响原案卷与旧判读。";
  } else {
    el("draw-note").textContent = activeCase ? "正在查看存档原图。" :
      modes[mode] + " 外缘 " + sketch.outline.length + " 点，脉线 " + sketch.veins.length + " 笔。";
  }
  el("raw").value = JSON.stringify(sketch);
  for (const button of el("tools").querySelectorAll("[data-tool]")) {
    button.setAttribute("aria-pressed", String(button.dataset.tool === mode));
  }
  syncVeinBar();
}

function syncVeinBar() {
  const bar = el("vein-edit-bar");
  if (!bar) return;
  bar.hidden = !veinEdit;
  if (!veinEdit) return;
  el("vein-edit-count").textContent = "新笔 " + veinEdit.points.length + " 点（每笔至少 2 点）";
  el("vein-submit").disabled = busy || veinEdit.index == null || veinEdit.points.length < 2;
  el("vein-undo-point").disabled = busy || veinEdit.points.length === 0;
  el("vein-redraw").disabled = busy || veinEdit.points.length === 0;
  el("vein-pick").disabled = busy;
  el("vein-repick").disabled = busy;
  el("vein-cancel").disabled = busy;
}

function syncControls() {
  for (const id of ["blank", "sample", "case-list", "import", "verdict-list", "taxon"]) el(id).disabled = busy;
  el("submit").disabled = busy || Boolean(activeCase) || !data;
  el("title").readOnly = busy || Boolean(activeCase);
  el("rerun").disabled = busy || !activeCase;
  el("add-ref").disabled = busy || !activeCase || Boolean(activeCase.enrolled);
  el("tools").hidden = Boolean(activeCase);
  el("start-vein-edit").hidden = !activeCase;
  el("start-vein-edit").disabled = busy || !activeCase ||
    !Array.isArray(activeCase.sketch?.veins) || activeCase.sketch.veins.length === 0;
  syncVeinBar();
}

function draft(form, title) {
  sketch = structuredClone(form);
  activeCase = activeVerdict = null;
  veinEdit = null;
  locateIndex = null;
  edits = [];
  pending = [];
  mode = "outline";
  channel = "proportion";
  drawing.dataset.frame = form.outline.length ? "" : "fixed";
  el("title").value = title;
  el("case-list").value = "";
  renderRevisionPanel();
  renderResults();
  syncControls();
}

function renderRevisionPanel() {
  const panel = el("revision-panel");
  const items = activeCase?.revisions ?? [];
  panel.hidden = items.length === 0;
  el("revision-list").replaceChildren(...items.map((rev) => {
    const row = document.createElement("div");
    row.className = "revision-item";
    const text = document.createElement("div");
    text.className = "revision-item-text";
    const title = document.createElement("strong");
    title.textContent = rev.title;
    const location = document.createElement("span");
    location.className = "revision-loc";
    const index = Number.isInteger(rev.vein_index) ? rev.vein_index : rev.change?.vein_index;
    location.textContent = "改位：" +
      (Number.isInteger(index) ? veinLocationText(activeCase.sketch.veins, index) : "一笔脉线") +
      " · 新判读 " + (rev.runs ?? 0) + " 次 · " + new Date(rev.created_at).toLocaleString();
    text.append(title, location);
    const actions = document.createElement("div");
    actions.className = "revision-actions";
    const open = document.createElement("button");
    open.type = "button";
    open.textContent = "打开新稿";
    open.dataset.openRevision = rev.id;
    const locate = document.createElement("button");
    locate.type = "button";
    locate.textContent = "定位改位";
    locate.dataset.locateRevision = rev.id;
    actions.append(open, locate);
    row.append(text, actions);
    return row;
  }));

  const origin = el("revision-origin");
  if (activeCase?.source_id) {
    origin.hidden = false;
    const index = Number.isInteger(activeCase.vein_index) ? activeCase.vein_index
      : activeCase.change?.vein_index;
    el("revision-origin-text").textContent =
      "这是从《" + (activeCase.change?.source_title ?? "原案卷") + "》派生的改笔新稿：" +
      (Number.isInteger(index) ? veinLocationText(sketch.veins, index) : "一笔脉线") +
      " 已替换；未选中的脉笔、基尖和外缘保持原样，原案卷未被覆盖。";
    el("open-source-case").dataset.sourceId = activeCase.source_id;
  } else {
    origin.hidden = true;
    delete el("open-source-case").dataset.sourceId;
  }
}

function openCase(item, verdictId = item.active_verdict ?? item.verdicts[0]?.id) {
  veinEdit = null;
  locateIndex = null;
  activeCase = item;
  sketch = item.sketch;
  el("title").value = item.title;
  el("case-list").value = item.id;
  el("sample").value = "";
  renderRevisionPanel();
  showVerdict(verdictId);
  syncControls();
}

function showVerdict(id) {
  activeVerdict = activeCase.verdicts.find(item => item.id === id);
  candidateIndex = 0;
  channel = "proportion";
  renderResults();
}

function fmt(value) { return value == null ? "—" : value.toFixed(3); }

function evidenceLabel(name, part) {
  if (!part.used) return labels[name] + " · 至少一图未记录";
  let metrics;
  if (name === "proportion") metrics = "面积比 " + fmt(part.query.area) + " / " + fmt(part.reference.area);
  if (name === "margin") metrics = "细 " + fmt(part.query.fine) + " / " + fmt(part.reference.fine) +
      "，粗 " + fmt(part.query.coarse) + " / " + fmt(part.reference.coarse);
  if (name === "veins") metrics = "侧脉 " + part.query.branch_count + " / " + part.reference.branch_count + " 笔";
  return labels[name] + " · " + metrics + " · 距离 " + fmt(part.distance);
}

function renderResults() {
  const result = activeVerdict?.result;
  const outcome = el("outcome");
  outcome.dataset.rejected = String(Boolean(result && !result.suggested));
  outcome.textContent = !result ? "选择试片或绘制一张叶片，提交后查看判读。" :
    (result.suggested ? "候选建议 · " + data.taxa[result.suggested] : messages[result.state]) +
    " ｜ 分差 " + fmt(result.gap) + " ｜ 参照 " + activeVerdict.reference_ids.length + " 张";
  el("history").hidden = !result;
  el("enroll").hidden = !activeCase;
  el("add-ref").textContent = activeCase?.enrolled ? "已补录 · " + data.taxa[activeCase.enrolled.taxon] : "补录";
  const list = el("verdict-list");
  list.replaceChildren(...(activeCase?.verdicts ?? []).map((item, index, all) =>
    option(item.id, "第 " + (all.length - index) + " 次 · " + new Date(item.created_at).toLocaleTimeString())));
  if (result) list.value = activeVerdict.id;
  el("candidates").replaceChildren();
  for (const [index, candidate] of (result?.candidates ?? []).entries()) {
    const button = document.createElement("button");
    button.className = "candidate";
    button.setAttribute("aria-pressed", String(index === candidateIndex));
    const name = document.createElement("span");
    name.textContent = data.taxa[candidate.taxon];
    const distance = document.createElement("span");
    distance.textContent = fmt(candidate.distance);
    button.append(name, distance);
    button.onclick = () => { candidateIndex = index; renderResults(); };
    el("candidates").append(button);
  }
  const candidate = result?.candidates[candidateIndex];
  el("comparison").hidden = !candidate;
  const proof = candidate?.parts[channel];
  renderSketch(proof?.used ? proof.query : null);
  if (!candidate) return;
  el("reference-title").textContent = candidate.reference_title;
  renderDrawing(refDrawing, candidate.reference_sketch, proof?.used ? proof.reference : null);
  el("evidence").replaceChildren();
  for (const [name, part] of Object.entries(candidate.parts)) {
    const button = document.createElement("button");
    button.type = "button";
    button.dataset.channel = name;
    button.textContent = evidenceLabel(name, part);
    button.setAttribute("aria-pressed", String(name === channel));
    button.disabled = !part.used;
    button.onclick = () => { channel = name; renderResults(); };
    el("evidence").append(button);
  }
}

function checkpoint() { edits.push([structuredClone(sketch), structuredClone(pending)]); }

/* ---------------- 一笔脉线修订（客户端隔离编辑，提交才落库） ---------------- */

function startVeinEdit() {
  if (busy || !activeCase) return;
  const veins = activeCase.sketch.veins ?? [];
  if (!veins.length) {
    status("这份存稿没有脉线，无法选择脉笔编辑。", true);
    return;
  }
  veinEdit = {index: null, points: []};
  locateIndex = null;
  const pick = el("vein-pick");
  pick.replaceChildren(
    new Option("在图上点选脉线，或在此选择…", ""),
    ...veins.map((vein, index) => new Option(
      veinLocationText(veins, index) + "（" + vein.points.length + " 点）", String(index))),
  );
  pick.value = "";
  el("vein-edit-target").textContent = "尚未选择脉笔";
  channel = "veins";
  candidateIndex = 0;
  renderResults();
  status("已进入改笔模式：选择一笔侧脉后，沿修正走向逐点点击描出新笔。");
}

function chooseVein(index) {
  if (!veinEdit || !Number.isInteger(index) || !sketch.veins[index]) return;
  veinEdit.index = index;
  veinEdit.points = [];
  el("vein-pick").value = String(index);
  el("vein-edit-target").textContent =
    veinLocationText(sketch.veins, index) + "，原笔 " + sketch.veins[index].points.length + " 点";
  renderSketch();
  status("已选中" + veinLocationText(sketch.veins, index) + "：沿修正后的走向逐点点击，至少 2 点。");
}

function cancelVeinEdit() {
  veinEdit = null;
  el("vein-edit-bar").hidden = true;
  renderSketch();
  status("已取消改笔：未提交的新笔没有写入任何案卷。");
}

function distanceToSegment(point, a, b) {
  const dx = b[0] - a[0], dy = b[1] - a[1];
  const lengthSquared = dx * dx + dy * dy;
  let t = lengthSquared ? ((point[0] - a[0]) * dx + (point[1] - a[1]) * dy) / lengthSquared : 0;
  t = Math.max(0, Math.min(1, t));
  return Math.hypot(point[0] - (a[0] + t * dx), point[1] - (a[1] + t * dy));
}

function hitVein(point) {
  const ctm = drawing.getScreenCTM();
  const unitsPerPixel = ctm ? Math.hypot(ctm.a, ctm.b) : 1;
  const tolerance = 8 / Math.max(unitsPerPixel, 0.01);
  let best = null;
  let bestDistance = tolerance;
  sketch.veins.forEach((vein, index) => {
    for (let i = 0; i < vein.points.length - 1; i += 1) {
      const distance = distanceToSegment(point, vein.points[i], vein.points[i + 1]);
      if (distance < bestDistance) { bestDistance = distance; best = index; }
    }
  });
  return best;
}

function handleVeinClick(point, rounded) {
  if (!veinEdit) return;
  if (veinEdit.index == null) {
    const index = hitVein(point);
    if (index == null) {
      status("请点击图中的某一笔脉线，或用改笔条上的下拉选择。", true);
      return;
    }
    chooseVein(index);
    return;
  }
  veinEdit.points.push(rounded);
  renderSketch();
}

async function submitVeinRevision() {
  if (!veinEdit || veinEdit.index == null) throw new Error("请先选择要修改的一笔脉线。");
  if (veinEdit.points.length < 2) throw new Error("新笔至少需要 2 个点。");
  const sourceId = activeCase.id;
  const body = {vein_index: veinEdit.index, points: veinEdit.points};
  const created = await request("/api/cases/" + sourceId + "/revise", body);
  veinEdit = null;
  locateIndex = null;
  openCase(created, created.active_verdict);
  await loadLists();
  status("改笔稿已提交并完成重新判读：原案卷仍可找到新稿与改位，原稿和旧判读原样保留。");
}

el("start-vein-edit").onclick = () => { if (!busy) startVeinEdit(); };
el("vein-pick").onchange = (event) => {
  if (event.target.value === "") return;
  chooseVein(Number(event.target.value));
};
el("vein-repick").onclick = () => {
  if (!veinEdit) return;
  veinEdit.index = null;
  veinEdit.points = [];
  el("vein-pick").value = "";
  el("vein-edit-target").textContent = "尚未选择脉笔";
  renderSketch();
  status("请直接点击图中要修改的脉线，或重新下拉选择。");
};
el("vein-undo-point").onclick = () => {
  if (veinEdit && veinEdit.points.length) { veinEdit.points.pop(); renderSketch(); }
};
el("vein-redraw").onclick = () => {
  if (veinEdit) { veinEdit.points = []; renderSketch(); status("已清空新笔点，可重新描这一笔。"); }
};
el("vein-cancel").onclick = cancelVeinEdit;
el("vein-submit").onclick = () => perform(submitVeinRevision);
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && veinEdit && !busy) cancelVeinEdit();
});

el("revision-list").addEventListener("click", (event) => {
  const openButton = event.target.closest("[data-open-revision]");
  const locateButton = event.target.closest("[data-locate-revision]");
  if (openButton) {
    perform(async () => {
      const item = await request("/api/cases/" + openButton.dataset.openRevision);
      openCase(item);
      await loadLists();
      status("已打开改笔新稿及其判读。");
    });
  } else if (locateButton) {
    const revision = activeCase?.revisions.find((item) => item.id === locateButton.dataset.locateRevision);
    if (!revision) return;
    locateIndex = Number.isInteger(revision.vein_index) ? revision.vein_index : revision.change?.vein_index;
    channel = "veins";
    candidateIndex = 0;
    renderResults();
    drawing.scrollIntoView({behavior: "smooth", block: "center"});
    status("已在原稿脉图上用琥珀色光环标出修改位置；下方证据仍是旧判读的原脉图。");
  }
});
el("open-source-case").onclick = () => perform(async () => {
  const sourceId = el("open-source-case").dataset.sourceId;
  if (!sourceId) return;
  openCase(await request("/api/cases/" + sourceId));
  await loadLists();
  status("已回到原案卷：原稿、旧判读与改笔稿索引均原样可查。");
});

/* ---------------- 原有逐点描图工作流 ---------------- */

drawing.addEventListener("click", (event) => {
  if (busy) return;
  const point = new DOMPoint(event.clientX, event.clientY).matrixTransform(drawing.getScreenCTM().inverse());
  const xy = [Math.round(point.x * 100) / 100, Math.round(point.y * 100) / 100];
  if (veinEdit) { handleVeinClick([point.x, point.y], xy); return; }
  if (activeCase) return;
  if ((mode === "base" || mode === "tip") && !sketch.outline.length) return;
  checkpoint();
  drawing.dataset.frame = "fixed";
  if (mode === "outline") sketch.outline.push(xy);
  else if (mode === "base" || mode === "tip") {
    const squared = (p) => (p[0] - point.x) ** 2 + (p[1] - point.y) ** 2;
    sketch[mode] = sketch.outline.reduce((best, p, i) => squared(p) < squared(sketch.outline[best]) ? i : best, 0);
  } else pending.push(xy);
  renderSketch();
});

for (const button of el("tools").querySelectorAll("[data-tool]")) {
  button.onclick = () => {
    if (busy) return;
    if (pending.length) { status("请先结束当前脉线，或撤销草稿点。", true); return; }
    mode = button.dataset.tool;
    renderSketch();
  };
}
el("commit-stroke").onclick = () => {
  if (busy) return;
  if (pending.length < 2) { status("每笔脉线至少 2 点。", true); return; }
  checkpoint();
  sketch.veins.push({kind: mode, points: pending});
  pending = [];
  renderSketch();
  status("脉线已加入描图。");
};
el("undo").onclick = () => {
  if (busy || !edits.length) return;
  [sketch, pending] = edits.pop();
  renderSketch();
};
el("blank").onclick = () => {
  el("sample").value = "";
  draft(emptySketch(), "");
  status("已打开空白描图。");
};
el("sample").onchange = (event) => {
  const selected = data.trials.find(item => item.id === event.target.value);
  if (selected) { draft(selected.sketch, selected.title); status("已载入合成试片。"); }
};
el("import").onclick = () => {
  try {
    const raw = JSON.parse(el("raw").value);
    if (!raw || !Array.isArray(raw.outline) || !Array.isArray(raw.veins ?? []))
      throw new Error("描图需要 outline 和可选的 veins 数组。");
    const point = (p) => Array.isArray(p) && p.length === 2 && p.every(x => Number.isFinite(x) && Math.abs(x) <= 1e6);
    if (raw.outline.length > 512 || !raw.outline.every(point) || (raw.veins ?? []).length > 40 ||
        !(raw.veins ?? []).every(v => v && ["midrib", "branch"].includes(v.kind)
          && Array.isArray(v.points) && v.points.length <= 64 && v.points.every(point)))
      throw new Error("描图的坐标或脉线结构无效。");
    draft({...raw, veins: raw.veins ?? []}, el("title").value);
    status("已载入描图。");
  } catch (error) { status("导入失败 · " + error.message, true); }
};
el("case-list").onchange = (event) => perform(async () => {
  if (!event.target.value) return;
  openCase(await request("/api/cases/" + event.target.value));
  status("已打开存档。");
});
el("verdict-list").onchange = (event) => showVerdict(event.target.value);
el("analyze").onsubmit = (event) => {
  event.preventDefault();
  if (activeCase) return;
  perform(async () => {
    if (pending.length) throw new Error("请先结束正在绘制的脉线。");
    openCase(await request("/api/cases", {sketch, title: el("title").value}));
    await loadLists();
    status("观察稿及判读已存档。");
  });
};
el("rerun").onclick = () => perform(async () => {
  openCase(await request("/api/cases/" + activeCase.id + "/rerun", {}));
  await loadLists();
  status("重判已存档，可以切回之前的判读。");
});
el("enroll").onsubmit = (event) => {
  event.preventDefault();
  perform(async () => {
    const taxon = el("taxon").value;
    if (!taxon) throw new Error("请先选择虚构标本类。");
    const saved = await request("/api/cases/" + activeCase.id + "/enroll", {taxon});
    openCase(saved.case, activeVerdict.id);
    await loadLists();
    status("补录完成。用当前库重判可查看采用新参照的结果。");
  });
};

// 轻量自动化/调试钩子：浏览器检查可直接驱动这笔修订流程。
window.LeafProfileDesk = {
  get activeCase() { return activeCase; },
  get veinEdit() { return veinEdit ? structuredClone(veinEdit) : null; },
  startVeinEdit, chooseVein,
  addVeinPoint: (x, y) => handleVeinClick([x, y], [Math.round(x * 100) / 100, Math.round(y * 100) / 100]),
  cancelVeinEdit,
  submitVeinRevision,
};

renderSketch();
perform(async () => { await loadLists(); status("选择试片，或绘制自己的叶片轮廓。"); });
