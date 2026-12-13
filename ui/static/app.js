(() => {
  const $ = (id) => document.getElementById(id);
  const esc = (v) => String(v ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll(">", "&gt;").replaceAll('"', "&quot;");
  const fmt = (iso) => {
    if (!iso) return "Unknown";
    const d = new Date(`${String(iso).slice(0, 10)}T00:00:00Z`);
    return Number.isNaN(d.getTime()) ? esc(iso) : d.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
  };
  const DONE = new Set(["approved", "rejected", "archived"]);

  let state = null;
  let selected = null;
  let needsAction = true;
  let draftNote = "";
  // The person reviewing: typed once in the decision box, remembered in this browser.
  let me = "";
  try { me = localStorage.getItem("regwatch.me") || ""; } catch (_) { /* storage blocked */ }
  const saveMe = (v) => { me = v.trim(); try { localStorage.setItem("regwatch.me", me); } catch (_) { /* ignore */ } };
  const isMine = (owner) => !!me && String(owner || "").trim().toLowerCase() === me.toLowerCase();
  let onlyMine = false;
  let draftOwners = {};           // requirement/policy key -> owner typed by the reviewer
  const UNASSIGNED = "compliance-triage";
  const ownerInput = (attrs, owner, proposed) => {
    const v = owner === UNASSIGNED || /^unassigned/i.test(owner || "") ? "" : owner;
    const changed = proposed !== undefined && v !== proposed;
    return `<input class="owner-in${v ? "" : " unassigned"}${changed ? " changed" : ""}" list="owner-list" ${attrs}
      value="${esc(v)}" title="${esc(v)}" placeholder="Unassigned · pick or type an owner" aria-label="Task owner" autocomplete="off" />`;
  };
  const VIEWS = ["review", "tasks", "gaps", "sources", "audit"];
  let view = VIEWS.includes(location.hash.slice(1)) ? location.hash.slice(1) : "review";
  let onlyUnassigned = false;
  let onlySoon = false;

  // ---------- rendering ----------
  function renderHeader(s) {
    const busy = s.status === "running";
    $("run-btn").disabled = busy;
    $("run-btn").textContent = busy ? "Scanning…" : "Scan now";
    const down = Object.keys(s.sources_down || {});
    $("scan-meta").textContent = s.status === "error" ? `Scan failed: ${s.error}`
      : s.scanned_at ? `Last scan ${s.scanned_at} · ${s.sources_total - down.length} of ${s.sources_total} sources OK` : s.message;
    const reviewer = me || s.reviewer || "";
    $("avatar").textContent = reviewer.split(/[.\s_-]/).filter(Boolean).map((p) => p[0]).join("").slice(0, 2).toUpperCase() || "CO";
    $("avatar").setAttribute("aria-label", `Signed in as ${reviewer}`);
    const banner = $("source-banner");
    if (down.length) {
      banner.hidden = false;
      banner.innerHTML = `<strong>${down.map(esc).join(", ")} unreachable</strong> — publications from ${down.length > 1 ? "these sources are" : "this source is"} not being monitored. Silence here does not mean no new rules.`;
    } else banner.hidden = true;
    $("out-dir").textContent = s.out_dir ? `Outputs: ${s.out_dir}` : "";
  }

  function renderKpis(s) {
    const k = s.kpis || {};
    $("kpis").hidden = !s.items?.length;
    $("k-overdue").textContent = k.overdue ?? 0;
    $("k-due").textContent = k.due_soon ?? 0;
    $("k-due-sub").textContent = k.next_due ? `next: ${k.next_due.slice(0, 40)}` : "nothing due soon";
    $("k-await").textContent = k.awaiting ?? 0;
    $("k-await-sub").textContent = `${k.awaiting_low ?? 0} low-confidence`;
    $("k-tasks").textContent = k.open_tasks ?? 0;
    $("k-tasks-sub").textContent = `${k.unassigned_tasks ?? 0} with no owner`;
    $("k-gaps").textContent = k.gaps ?? 0;
  }

  function fillSelect(id, values, label) {
    const sel = $(id);
    const keep = sel.value;
    sel.innerHTML = `<option value="">${label}</option>` + [...new Set(values)].sort().map((v) => `<option>${esc(v)}</option>`).join("");
    sel.value = keep;
  }

  function visibleItems() {
    const q = $("search").value.trim().toLowerCase();
    const reg = $("f-reg").value, regime = $("f-regime").value, level = $("f-level").value;
    return (state?.items || []).filter((i) =>
      (!needsAction || !DONE.has(i.status_key)) &&
      (!reg || i.regulator === reg) &&
      (!regime || i.regimes.includes(regime)) &&
      (!level || i.level === level) &&
      (!q || [i.title, i.regulator, ...(i.requirements || []).map((r) => `${r.ref} ${r.text}`)].join(" ").toLowerCase().includes(q)));
  }

  function dueClass(i) {
    return i.status_key === "overdue" ? "red" : ["upcoming", "unknown"].includes(i.status_key) ? "amber" : "";
  }

  function renderQueue() {
    const items = visibleItems();
    const actionCount = (state?.items || []).filter((i) => !DONE.has(i.status_key)).length;
    $("f-action").textContent = `Needs action · ${actionCount}`;
    if (!state?.items?.length) {
      $("queue").innerHTML = `<li class="empty">${state?.status === "running" ? "Scanning regulators…" : "Run a scan to load publications from CBUAE, SCA, DFSA, VARA and FATF."}</li>`;
      return;
    }
    if (!items.length) {
      $("queue").innerHTML = `<li class="empty">Nothing matches these filters.</li>`;
      return;
    }
    $("queue").innerHTML = items.map((i) => `<li>
      <button type="button" class="qbtn" data-id="${esc(i.id)}" aria-pressed="${i.id === selected}">
        <div class="qmeta"><span class="pill ${i.status_key}">${esc(i.status)}</span><b>${esc(i.regulator)}</b><span>· ${esc(i.regimes.join(", "))}</span></div>
        <div class="qtitle" dir="auto">${esc(i.title)}</div>
        <div class="qdue"><span class="${dueClass(i)}">${esc(i.queue_due)}</span><span>${i.confidence != null ? `conf ${Number(i.confidence).toFixed(2)}` : ""}${i.requirements.length ? ` · ${i.requirements.length} requirement${i.requirements.length > 1 ? "s" : ""}` : ""}${i.gaps ? ` · ${i.gaps} gap${i.gaps > 1 ? "s" : ""}` : ""}</span></div>
      </button></li>`).join("");
  }

  function renderDetail() {
    const i = (state?.items || []).find((x) => x.id === selected);
    const box = $("detail");
    if (!i) {
      box.innerHTML = `<div class="empty-detail"><h2>Nothing selected</h2><p class="muted">${state?.items?.length ? "Pick an item from the queue to review it." : "Scan, then pick an item from the queue to review it."}</p></div>`;
      return;
    }
    const dk = ["overdue", "upcoming", "unknown"].includes(i.status_key) ? i.status_key : "";
    const reqs = i.requirements.length ? i.requirements.map((r) => `<div class="req">
        <div class="meta"><b>${esc(r.ref)}</b><span>· citation verified ✓</span>${i.confidence != null ? `<span>· confidence ${Number(i.confidence).toFixed(2)}</span>` : ""}</div>
        <div class="text">${esc(r.text)}</div>
        ${r.quote ? `<div class="quote" dir="auto">“${esc(r.quote)}”</div>` : ""}</div>`).join("")
      : `<p class="muted">No obligation extracted. ${DONE.has(i.status_key) ? "" : "If you approve, a manual-assessment task is created."}</p>`;
    const impact = i.impact.length ? i.impact.map((m) => `<div class="imp ${m.kind}"><div class="name">${esc(m.name)}</div><div class="note">${esc(m.note)}</div></div>`).join("")
      : `<p class="muted">No impact proposed.</p>`;
    const flags = [...i.conflicts.map((c) => `Agent disagreement — ${c}`), ...(i.lane === "low" && i.lane_reason ? [`Low-confidence lane: ${i.lane_reason}`] : [])]
      .map((f) => `<p class="flag">⚑ ${esc(f)}</p>`).join("");
    const scanningNow = state.status === "running";
    const canPropose = !i.decision && i.phase !== "archived" && !scanningNow;
    let ownerCell;
    if (i.tasks.length) {
      ownerCell = (t) => scanningNow ? esc(t.owner === UNASSIGNED ? "Unassigned (gap)" : t.owner)
        : ownerInput(`data-task="${esc(t.id)}"`, t.owner);
    } else if (canPropose) {
      ownerCell = (t) => {
        const proposed = /^unassigned/i.test(t.owner) ? "" : t.owner;
        const k = `${i.id}|${t.key}`;
        return ownerInput(`data-key="${esc(t.key)}"`, k in draftOwners ? draftOwners[k] : proposed, proposed);
      };
    } else {
      ownerCell = (t) => esc(t.owner);
    }
    const rows = i.tasks.length ? i.tasks : i.proposed_tasks;
    const hint = i.tasks.length && !scanningNow ? `<p class="assign-hint">Reassign a task by changing its owner. Every change is logged with your name.</p>`
      : canPropose && rows.length ? `<div class="assign-bar"><p class="assign-hint">Assign or change owners before you approve. Red = no owner yet. Changes are logged with your name.</p>
          <button type="button" class="btn-mini" data-me="gaps">Assign unassigned to me</button>
          <button type="button" class="btn-mini" data-me="all">Assign all to me</button></div>` : "";
    const tasks = rows.length ? `${hint}<div class="tablewrap"><table><thead><tr><th>Task</th><th>Owner</th><th>Due</th><th>Priority</th></tr></thead><tbody>
        ${rows.map((t) => `<tr><td>${esc(t.task)}</td><td>${ownerCell(t)}</td><td>${t.due ? fmt(t.due) : "—"}</td><td class="prio">${esc(t.priority)}</td></tr>`).join("")}</tbody></table></div>`
      : `<p class="muted">No task proposed.</p>`;

    const scanning = state.status === "running";
    let decision;
    if (i.decision) {
      const rej = i.decision.action === "reject";
      decision = `<div class="decided ${rej ? "rejected" : ""}"><strong>${rej ? "Marked not applicable" : i.decision.action === "edit" ? "Approved with edits" : "Approved"}</strong> by ${esc(i.decision.reviewer)}${i.decision.comment ? ` — “${esc(i.decision.comment)}”` : ""}</div>`;
    } else if (i.phase === "archived") {
      decision = `<div class="decided rejected"><strong>Archived by the agents as not relevant.</strong> Kept here for audit.</div>`;
    } else {
      decision = `<div class="decide">
        <div class="me-row">
          <label for="me">Your name <span class="muted">(signs this decision)</span></label>
          <input id="me" type="text" value="${esc(me)}" placeholder="Type your name, e.g. Anastasia Shilo" autocomplete="name" />
        </div>
        <label for="note">Decision note (required for "Edit" and "Not applicable")</label>
        <textarea id="note" rows="2" placeholder="Why, and what you checked…">${esc(draftNote)}</textarea>
        <div class="err" id="note-err" role="alert"></div>
        <div class="actions">
          <button type="button" class="btn primary" data-act="approve"${scanning ? " disabled" : ""}>Approve &amp; create tasks</button>
          <button type="button" class="btn secondary" data-act="edit"${scanning ? " disabled" : ""}>Approve with edits</button>
          <button type="button" class="btn danger" data-act="reject"${scanning ? " disabled" : ""}>Not applicable</button>
          ${scanning ? `<span class="signed">Scan running · decide once it finishes</span>` : ""}
          <span class="signed" id="signed-as">${me ? `Signed as ${esc(me)}` : "Type your name to sign"} · logged to audit trail</span>
        </div></div>`;
    }

    box.innerHTML = `
      <div class="dhead"><span class="pill ${i.status_key}">${esc(i.status)}</span>
        <span class="who">${esc(i.regulator)} · ${esc(i.level)}${i.country && i.country !== "INTL" ? ` · ${esc(i.country)}` : ""} · ${esc(i.regimes.join(", "))}</span>
        <span class="spacer"></span>${i.url ? `<a href="${esc(i.url)}" target="_blank" rel="noopener noreferrer">Open source ↗</a>` : ""}</div>
      <h2 class="title" dir="auto">${esc(i.title)}</h2>
      <div class="dates">
        <div class="date"><div class="lbl">Published</div><div class="val">${fmt(i.published)}</div><div class="note">${esc(i.published_note)}</div></div>
        <div class="date"><div class="lbl">Applies from</div><div class="val">${fmt(i.applies)}</div><div class="note">${esc(i.applies_note)}</div></div>
        <div class="date ${dk}"><div class="lbl">Our deadline</div><div class="val">${esc(i.deadline)}</div><div class="note">${esc(i.deadline_note)}</div></div>
      </div>
      ${flags}
      <h3>Requirements</h3>${reqs}
      <h3>Impact on our policies, controls and products</h3>${impact}
      <h3>${i.tasks.length ? "Tasks created" : "Proposed tasks"}</h3>${tasks}
      ${decision}
      <h3>Audit trail</h3>
      <ol class="trail">${i.trail.map((a) => `<li>${esc(fmt(a.date))} ${esc(a.ts)} — ${esc(a.actor)}: ${esc(a.action)}</li>`).join("") || "<li>No events yet.</li>"}</ol>`;
  }

  // ---------- My tasks ----------
  function setView(v) {
    view = v;
    VIEWS.forEach((x) => ($(`view-${x}`).hidden = x !== v));
        document.querySelectorAll(".nav a[data-view]").forEach((a) => {
      const on = a.dataset.view === v;
      a.classList.toggle("active", on);
      if (on) a.setAttribute("aria-current", "page"); else a.removeAttribute("aria-current");
    });
    if (location.hash !== `#${v}`) history.replaceState(null, "", `#${v}`);
    render();
  }

  function visibleTasks() {
    const q = $("t-search").value.trim().toLowerCase();
    const owner = $("t-owner").value, reg = $("t-reg").value, prio = $("t-prio").value;
    return (state?.tasks || []).filter((t) =>
      (!onlyUnassigned || t.unassigned) &&
      (!onlyMine || isMine(t.owner)) &&
      (!onlySoon || (t.days_left != null && t.days_left <= 30)) &&
      (!owner || t.owner === owner) &&
      (!reg || t.regulator === reg) &&
      (!prio || t.priority === prio) &&
      (!q || [t.title, t.regulator, t.owner, t.item_title].join(" ").toLowerCase().includes(q)));
  }

  function dueCell(t) {
    if (!t.due) return "—";
    const d = t.days_left;
    const cls = d < 0 ? "due-red" : d <= 30 ? "due-amber" : "";
    const rel = d < 0 ? `${-d} day${d === -1 ? "" : "s"} overdue` : d === 0 ? "due today" : `in ${d} day${d === 1 ? "" : "s"}`;
    return `<span class="${cls}">${fmt(t.due)}</span><span class="sub">${rel}</span>`;
  }

  function renderTasks() {
    const all = state?.tasks || [];
    $("nav-tasks").textContent = all.length || "";
    fillSelect("t-owner", all.map((t) => t.owner), "All owners");
    fillSelect("t-reg", all.map((t) => t.regulator), "All regulators");
    const rows = visibleTasks();
    const unassigned = all.filter((t) => t.unassigned).length;
    const overdue = all.filter((t) => t.days_left != null && t.days_left < 0).length;
    $("tasks-summary").textContent = `${all.length} open · ${unassigned} unassigned · ${overdue} overdue`;
    if (!all.length) {
      $("tasks-body").innerHTML = `<p class="empty">No tasks yet. Approve an item in the Review queue and its tasks appear here.</p>`;
      return;
    }
    if (!rows.length) {
      $("tasks-body").innerHTML = `<p class="empty">No tasks match these filters.</p>`;
      return;
    }
    $("tasks-body").innerHTML = `<div class="tablewrap"><table>
      <thead><tr><th>Task</th><th>Owner</th><th>Due</th><th>Priority</th><th>Regulation</th><th>Status</th></tr></thead>
      <tbody>${rows.map((t) => `<tr>
        <td>${esc(t.title)}<span class="sub">${esc(t.task_id)}</span></td>
        <td>${state.status === "running" ? (t.unassigned ? `<span class="owner-gap">Unassigned (gap)</span>` : esc(t.owner)) : ownerInput(`data-task="${esc(t.task_id)}"`, t.owner)}</td>
        <td>${dueCell(t)}</td>
        <td class="prio">${esc(t.priority)}</td>
        <td>${t.item_id ? `<button type="button" class="linkbtn" data-item="${esc(t.item_id)}">${esc(t.regulator)} · ${esc((t.item_title || "").slice(0, 60))}${(t.item_title || "").length > 60 ? "…" : ""}</button>`
              : esc(t.regulator)}${t.source_url ? `<span class="sub"><a href="${esc(t.source_url)}" target="_blank" rel="noopener noreferrer">Source ↗</a></span>` : ""}</td>
        <td>${esc(t.status)}</td></tr>`).join("")}</tbody></table></div>`;
  }

  // ---------- "My tasks" box on the review page ----------
  function renderMine() {
    const box = $("mine");
    const all = state?.tasks || [];
    if (!all.length && !me) { box.hidden = true; return; }
    box.hidden = false;
    const mine = all.filter((t) => isMine(t.owner));
    $("mine-title").textContent = me ? `My tasks · ${me}` : "My tasks";
    $("mine-count").textContent = mine.length ? String(mine.length) : "";
    if (!me) { $("mine-list").innerHTML = `<li class="empty">Type your name in the decision box to see your tasks here.</li>`; return; }
    if (!mine.length) { $("mine-list").innerHTML = `<li class="empty">Nothing assigned to ${esc(me)} yet. Use “Assign to me” before approving.</li>`; return; }
    $("mine-list").innerHTML = mine.map((t) => `<li><button type="button" class="mine-btn" data-item="${esc(t.item_id || "")}">
        <span class="mine-task">${esc(t.title)}</span>
        <span class="mine-meta"><span class="${t.days_left != null && t.days_left < 0 ? "due-red" : t.days_left != null && t.days_left <= 30 ? "due-amber" : ""}">Due ${t.due ? fmt(t.due) : "—"}</span> · ${esc(t.priority)} · ${esc(t.regulator)}</span>
      </button></li>`).join("");
  }

  // ---------- Gaps ----------
  const itemLink = (id, regulator, title) => id
    ? `<button type="button" class="linkbtn" data-item="${esc(id)}">${esc(regulator)} · ${esc((title || "").slice(0, 70))}${(title || "").length > 70 ? "…" : ""}</button>`
    : esc(regulator);

  function renderGaps() {
    const all = state?.gaps_list || [];
    $("nav-gaps").textContent = all.length || "";
    fillSelect("g-reg", all.map((g) => g.regulator), "All regulators");
    const q = $("g-search").value.trim().toLowerCase(), kind = $("g-kind").value, reg = $("g-reg").value;
    const rows = all.filter((g) => (!kind || g.kind === kind) && (!reg || g.regulator === reg) &&
      (!q || [g.what, g.regulator, g.item_title, g.owner].join(" ").toLowerCase().includes(q)));
    const nGap = all.filter((g) => g.kind === "gap").length;
    $("gaps-summary").textContent = `${nGap} with no policy · ${all.length - nGap} weak match`;
    if (!all.length) { $("gaps-body").innerHTML = `<p class="empty">${state?.items?.length ? "No gaps: every requirement maps to an internal policy." : "Run a scan first."}</p>`; return; }
    if (!rows.length) { $("gaps-body").innerHTML = `<p class="empty">No gaps match these filters.</p>`; return; }
    $("gaps-body").innerHTML = `<div class="tablewrap"><table>
      <thead><tr><th>Type</th><th>Requirement / policy</th><th>Owner</th><th>Regulation</th><th>Our deadline</th><th>Review</th></tr></thead>
      <tbody>${rows.map((g) => `<tr>
        <td><span class="kind-${g.kind}">${g.kind === "gap" ? "No policy" : `Weak match ${g.fit != null ? Number(g.fit).toFixed(2) : ""}`}</span></td>
        <td>${esc(g.what)}</td>
        <td>${g.owner ? esc(g.owner) : `<span class="owner-gap">Owner needed</span>`}</td>
        <td>${itemLink(g.item_id, g.regulator, g.item_title)}<span class="sub">${esc((g.regimes || []).join(", "))}</span></td>
        <td>${esc(g.deadline)}</td>
        <td><span class="pill ${esc(g.status_key)}">${esc(g.status)}</span></td></tr>`).join("")}</tbody></table></div>`;
  }

  // ---------- Sources ----------
  function renderSources() {
    const all = state?.sources_list || [];
    const down = all.filter((x) => !x.ok && x.status !== "not scanned").length;
    $("sources-summary").textContent = all.length ? `${all.length} regulators · ${down} down${state.scanned_at ? ` · last scan ${state.scanned_at}` : ""}` : "";
    if (!all.length) { $("sources-body").innerHTML = `<p class="empty">Run a scan to see the monitored regulators.</p>`; return; }
    $("sources-body").innerHTML = `<div class="tablewrap"><table>
      <thead><tr><th>Regulator</th><th>Level</th><th>Country</th><th>Channel</th><th>Status</th><th>Publications</th><th>Awaiting review</th><th>Latest published</th></tr></thead>
      <tbody>${all.map((x) => `<tr>
        <td><b>${esc(x.name)}</b><span class="sub mono">${esc(x.where)}</span></td>
        <td>${esc(x.level)}</td><td>${esc(x.country)}</td><td>${esc(x.kind)}</td>
        <td class="${x.ok ? "st-ok" : "st-down"}">${x.ok ? "OK" : esc(x.status)}</td>
        <td>${x.publications}</td><td>${x.awaiting}</td><td>${x.latest ? fmt(x.latest) : "Unknown"}</td></tr>`).join("")}</tbody></table></div>`;
  }

  // ---------- Audit trail ----------
  function renderAudit() {
    const a = state?.audit || { ok: true, count: 0, rows: [] };
    fillSelect("a-actor", a.rows.map((r) => r.actor), "All actors");
    fillSelect("a-reg", a.rows.map((r) => r.regulator).filter((r) => r !== "—"), "All regulators");
    const sum = $("audit-summary");
    sum.className = `small ${a.ok ? "chain-ok" : "chain-bad"}`;
    sum.textContent = a.count ? `${a.count} events · hash chain ${a.ok ? "verified ✓ (no edits or deletions)" : "BROKEN: log was altered"}` : "";
    const q = $("a-search").value.trim().toLowerCase(), actor = $("a-actor").value, reg = $("a-reg").value;
    const rows = a.rows.filter((r) => (!actor || r.actor === actor) && (!reg || r.regulator === reg) &&
      (!q || [r.action, r.doc_id, r.detail, r.actor, r.regulator].join(" ").toLowerCase().includes(q)));
    if (!a.rows.length) { $("audit-body").innerHTML = `<p class="empty">No events yet. Run a scan.</p>`; return; }
    if (!rows.length) { $("audit-body").innerHTML = `<p class="empty">No events match these filters.</p>`; return; }
    $("audit-body").innerHTML = `<div class="tablewrap"><table>
      <thead><tr><th>Time</th><th>Actor</th><th>Action</th><th>Regulation</th><th>Detail</th><th>Hash</th></tr></thead>
      <tbody>${rows.map((r) => `<tr>
        <td style="white-space:nowrap">${esc(r.ts)}</td>
        <td>${r.actor.startsWith("human") || r.actor.includes(".") && !r.actor.startsWith("agent") ? `<b>${esc(r.actor)}</b>` : esc(r.actor)}</td>
        <td>${esc(r.action)}</td>
        <td>${r.item_id ? `<button type="button" class="linkbtn" data-item="${esc(r.item_id)}">${esc(r.regulator)}</button>` : esc(r.regulator)}<span class="sub mono">${esc(r.doc_id)}</span></td>
        <td class="small">${esc(r.detail)}</td>
        <td class="mono">${esc(r.hash)}</td></tr>`).join("")}</tbody></table></div>`;
  }

  function render() {
    if (!state) return;
    renderHeader(state);
    renderKpis(state);
    $("owner-list").innerHTML = (state.owners || []).map((o) => `<option value="${esc(o)}"></option>`).join("");
    fillSelect("f-reg", (state.items || []).map((i) => i.regulator), "All regulators");
    fillSelect("f-regime", (state.items || []).flatMap((i) => i.regimes).filter((r) => r !== "—"), "All regimes");
    const vis = visibleItems();
    if (!vis.some((i) => i.id === selected)) selected = vis[0]?.id ?? null;
    renderQueue();
    renderDetail();
    renderTasks();
    renderMine();
    renderGaps();
    renderSources();
    renderAudit();
  }

  // ---------- events ----------
  document.querySelectorAll(".nav a[data-view]").forEach((a) => a.addEventListener("click", (e) => {
    e.preventDefault();
    setView(a.dataset.view);
  }));
  const goTasks = () => setView("tasks");
  $("kpi-tasks").addEventListener("click", goTasks);
  $("kpi-tasks").addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); goTasks(); } });
  $("t-unassigned").addEventListener("click", () => {
    onlyUnassigned = !onlyUnassigned;
    $("t-unassigned").classList.toggle("on", onlyUnassigned);
    $("t-unassigned").setAttribute("aria-pressed", String(onlyUnassigned));
    renderTasks();
  });
  $("t-mine").addEventListener("click", () => {
    onlyMine = !onlyMine;
    $("t-mine").classList.toggle("on", onlyMine);
    $("t-mine").setAttribute("aria-pressed", String(onlyMine));
    renderTasks();
  });
  $("mine-list").addEventListener("click", (e) => {
    const b = e.target.closest("[data-item]");
    if (!b || !b.dataset.item) return;
    openItem(e);
  });
  $("t-soon").addEventListener("click", () => {
    onlySoon = !onlySoon;
    $("t-soon").classList.toggle("on", onlySoon);
    $("t-soon").setAttribute("aria-pressed", String(onlySoon));
    renderTasks();
  });
  ["t-search", "t-owner", "t-reg", "t-prio"].forEach((id) => $(id).addEventListener("input", renderTasks));
  const openItem = (e) => {
    const b = e.target.closest("[data-item]");
    if (!b) return;
    selected = b.dataset.item;
    // Show the item even if it is already decided.
    const it = (state?.items || []).find((x) => x.id === selected);
    if (it && DONE.has(it.status_key) && needsAction) {
      needsAction = false;
      $("f-action").classList.remove("on");
      $("f-action").setAttribute("aria-pressed", "false");
    }
    ["search", "f-reg", "f-regime", "f-level"].forEach((id) => ($(id).value = ""));
    draftNote = "";
    setView("review");
  };
  ["tasks-body", "gaps-body", "audit-body"].forEach((id) => $(id).addEventListener("click", openItem));
  ["g-search", "g-kind", "g-reg"].forEach((id) => $(id).addEventListener("input", renderGaps));
  ["a-search", "a-actor", "a-reg"].forEach((id) => $(id).addEventListener("input", renderAudit));
  window.addEventListener("hashchange", () => {
    const v = location.hash.slice(1);
    if (VIEWS.includes(v) && v !== view) setView(v);
  });
  const goGaps = () => setView("gaps");
  $("kpi-gaps").addEventListener("click", goGaps);
  $("kpi-gaps").addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); goGaps(); } });
  $("queue").addEventListener("click", (e) => {
    const b = e.target.closest(".qbtn");
    if (!b) return;
    selected = b.dataset.id;
    draftNote = "";
    renderQueue();
    renderDetail();
  });

  function ownersFor(id) {
    const out = {};
    Object.entries(draftOwners).forEach(([k, v]) => { const [tid, key] = k.split("|"); if (tid === id) out[key] = v; });
    return out;
  }

  $("detail").addEventListener("input", (e) => {
    if (e.target.id !== "me") return;
    saveMe(e.target.value);
    e.target.removeAttribute("aria-invalid");
    $("signed-as").textContent = `${me ? `Signed as ${me}` : "Type your name to sign"} · logged to audit trail`;
    renderHeader(state);
    renderMine();
  });

  $("detail").addEventListener("click", (e) => {
    const b = e.target.closest("[data-me]");
    if (!b) return;
    if (!me) {
      $("me").setAttribute("aria-invalid", "true");
      $("note-err").textContent = "Type your name first, then assign tasks to yourself.";
      $("me").focus();
      return;
    }
    document.querySelectorAll("#detail .owner-in[data-key]").forEach((inp) => {
      if (b.dataset.me === "all" || !inp.value.trim()) draftOwners[`${selected}|${inp.dataset.key}`] = me;
    });
    renderDetail();
  });

  // Draft owner on a proposed task (sent with the decision).
  $("detail").addEventListener("input", (e) => {
    const inp = e.target.closest(".owner-in[data-key]");
    if (!inp) return;
    draftOwners[`${selected}|${inp.dataset.key}`] = inp.value.trim();
    inp.classList.toggle("unassigned", !inp.value.trim());
    inp.classList.add("changed");
  });

  // Reassign an existing task: saved when the field loses focus or Enter is pressed.
  async function reassign(inp) {
    const owner = inp.value.trim();
    if (inp.dataset.saving || owner === (inp.dataset.orig ?? inp.defaultValue)) return;
    inp.dataset.saving = "1";
    try {
      const res = await fetch("/api/task/assign", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ task_id: inp.dataset.task, owner, reviewer: me }) });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not reassign.");
      state = data;
      render();
    } catch (err) {
      inp.setCustomValidity(String(err.message || err));
      inp.reportValidity();
      delete inp.dataset.saving;
    }
  }
  ["detail", "tasks-body"].forEach((id) => {
    $(id).addEventListener("change", (e) => { const inp = e.target.closest(".owner-in[data-task]"); if (inp) reassign(inp); });
    $(id).addEventListener("keydown", (e) => {
      const inp = e.target.closest(".owner-in[data-task]");
      if (inp && e.key === "Enter") { e.preventDefault(); inp.blur(); }
    });
  });

  $("detail").addEventListener("input", (e) => {
    if (e.target.id === "note") {
      draftNote = e.target.value;
      e.target.removeAttribute("aria-invalid");
      $("note-err").textContent = "";
    }
  });

  $("detail").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-act]");
    if (!b) return;
    const action = b.dataset.act;
    const note = $("note");
    const meIn = $("me");
    if (!meIn.value.trim()) {
      meIn.setAttribute("aria-invalid", "true");
      $("note-err").textContent = "Type your name to sign this decision.";
      meIn.focus();
      return;
    }
    saveMe(meIn.value);
    if (action !== "approve" && !note.value.trim()) {
      note.setAttribute("aria-invalid", "true");
      $("note-err").textContent = action === "reject" ? "Say why this is not applicable before closing it." : "Describe what you changed.";
      note.focus();
      return;
    }
    document.querySelectorAll("[data-act]").forEach((x) => (x.disabled = true));
    try {
      const res = await fetch("/api/decision", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ thread_id: selected, action, comment: note.value, owners: ownersFor(selected), reviewer: me }) });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Decision failed.");
      draftNote = "";
      draftOwners = {};
      state = data;
      render();
    } catch (err) {
      $("note-err").textContent = String(err.message || err);
      document.querySelectorAll("[data-act]").forEach((x) => (x.disabled = false));
    }
  });

  $("f-action").addEventListener("click", () => {
    needsAction = !needsAction;
    $("f-action").classList.toggle("on", needsAction);
    $("f-action").setAttribute("aria-pressed", String(needsAction));
    render();
  });
  ["search", "f-reg", "f-regime", "f-level"].forEach((id) => $(id).addEventListener("input", render));

  $("run-btn").addEventListener("click", async () => {
    $("run-btn").disabled = true;
    try {
      const res = await fetch("/api/run", { method: "POST" });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Could not start the scan.");
      state = data;
      render();
    } catch (err) {
      $("scan-meta").textContent = String(err.message || err);
      $("run-btn").disabled = false;
    }
  });

  // Live updates: the server pushes the full state whenever it changes.
  const es = new EventSource("/api/stream");
  es.onmessage = (m) => {
    try {
      const next = JSON.parse(m.data);
      const a = document.activeElement;
      const typing = a?.id === "note" || a?.id === "me" || a?.classList?.contains("owner-in") || a?.classList?.contains("tsearch");
      state = next;
      if (!typing) render();
    } catch (err) { console.error(err); }
  };
  fetch("/api/state").then((r) => r.json()).then((s) => { state = s; setView(view); });
})();
