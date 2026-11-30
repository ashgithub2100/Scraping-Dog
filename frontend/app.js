const updates = [
  {
    title: "Maintenance announced",
    time: "07:30",
    status: "Scheduled",
    state: "scheduled",
    verification: "Schedule confirmed in demo",
    area: "Malviya Nagar, Sectors 2 and 3",
    guidance: "Check the scheduled service window before planning water use.",
    source: "Sample maintenance notice",
    excerpt: "Water service work is scheduled for Sectors 2 and 3 from 09:00 to 13:00.",
    sectors: ["Scheduled", "Scheduled"]
  },
  {
    title: "Disruption confirmed",
    time: "09:15",
    status: "Disrupted",
    state: "disrupted",
    verification: "Interruption confirmed in demo",
    area: "Malviya Nagar, Sectors 2 and 3",
    guidance: "Check for a follow-up notice before relying on the estimated end of maintenance.",
    source: "Sample service update",
    excerpt: "Water supply is interrupted in Sectors 2 and 3 while maintenance is underway.",
    sectors: ["Disrupted", "Disrupted"]
  },
  {
    title: "Partial restoration reported",
    time: "12:20",
    status: "Partially restored",
    state: "disrupted",
    verification: "Partial restoration confirmed in demo",
    area: "Sector 3 remains affected",
    guidance: "Residents in Sector 3 should check the next service update for restoration.",
    source: "Sample restoration notice",
    excerpt: "Water supply has resumed in Sector 2. Work continues in Sector 3 and a restoration time is unavailable.",
    sectors: ["Restored", "Disrupted"]
  }
];

const concepts = {
  bulletin: ["Resident bulletin", "See what’s affected and what residents should do."],
  operations: ["Evidence Desk", "Trace each service update to the notice that supports it."],
  neighborhood: ["Jaipur Area Board", "Select a sector to read its water supply advisory."]
};
const requestedView = new URLSearchParams(window.location.search).get("view");
const view = Object.hasOwn(concepts, requestedView) ? requestedView : "bulletin";
const [title, description] = concepts[view];
document.body.dataset.concept = view;
document.title = `${title} · CivicPulse`;
document.getElementById("title").textContent = title;
document.getElementById("concept-description").textContent = description;
document.querySelector(`[data-view="${view}"]`).setAttribute("aria-current", "page");

const sectors = [document.getElementById("sector-2"), document.getElementById("sector-3")];
const diagramBranches = document.querySelectorAll("#service-flow .flow-branch");
const bulletin = view === "bulletin";
const reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
let updateEffects = [];
let current = updates.length - 1;
let selectedSector = 1;
let playback = null;
const byId = id => document.getElementById(id);
const headlines = ["Water maintenance scheduled", "Water supply interrupted", "Water returns to Sector 2"];
const navLinks = document.querySelectorAll(".comparison a");
const lensButtons = document.querySelectorAll("#sector-lens button");
let evidenceSector = bulletin ? selectedSector : 0;
const residentButtons = document.querySelectorAll("#resident-selector button");
residentButtons.forEach((button, index) => {
  button.onclick = () => {
    stopReplay();
    selectedSector = evidenceSector = index;
    selectUpdate(updates[current]);
  };
});
byId("resident-source").onclick = () => {
  stopReplay();
  evidenceSector = selectedSector;
  showEvidence();
  byId("timeline-panel").open = true;
  lensButtons[selectedSector].focus();
};
function showEvidence() {
  const update = updates[current];
  const phrases = update.excerpt.match(/[^.!?]+[.!?]?/g).map(part => part.trim());
  const selectedPhrase = phrases.length === 1 ? 0 : evidenceSector;
  fields.excerpt.replaceChildren();
  phrases.forEach((phrase, index) => {
    if (index === selectedPhrase) {
      const mark = document.createElement("mark");
      mark.textContent = phrase;
      fields.excerpt.append(mark);
    } else fields.excerpt.append(phrase);
    fields.excerpt.append(" ");
  });
  const status = update.sectors[evidenceSector];
  const previous = updates[current - 1]?.sectors[evidenceSector];
  const change = previous === status ? "still " + status.toLowerCase() :
    previous ? previous + " → " + status : status;
  byId("change-summary").textContent = "Sector " + (evidenceSector + 2) + " · " + change;
  lensButtons.forEach((btn, index) => btn.setAttribute("aria-pressed", String(evidenceSector === index)));
}
lensButtons.forEach((btn, index) => {
  btn.onclick = () => {
    stopReplay();
    evidenceSector = index;
    showEvidence();
  };
});
function stopReplay() {
  clearInterval(playback);
  playback = null;
  byId("play").textContent = current === updates.length - 1 ? "Replay this incident" : "Continue replay";
}
byId("play").onclick = () => {
  if (playback !== null) return stopReplay();
  if (current === updates.length - 1) selectUpdate(updates[0]);
  byId("play").textContent = "Pause replay";
  playback = setInterval(() => {
    selectUpdate(updates[current + 1]);
    if (current === updates.length - 1) stopReplay();
  }, 3800);
};
byId("latest").onclick = () => {
  stopReplay();
  selectUpdate(updates.at(-1));
  byId("play").focus();
};
sectors.forEach((sector, index) => {
  sector.querySelector("button").onclick = () => {
    selectedSector = index;
    evidenceSector = index;
    selectUpdate(updates[current]);
  };
});
const fields = Object.fromEntries(
  ["status", "verification", "area", "checked", "guidance", "source", "excerpt"]
    .map(id => [id, document.getElementById(id)])
);
const list = document.getElementById("updates");
const buttons = updates.map(update => {
  const item = document.createElement("li");
  const button = document.createElement("button");
  const time = document.createElement("time");
  button.type = "button";
  time.dateTime = update.time;
  time.textContent = update.time;
  button.append(update.title, time);
  item.append(button);
  list.append(item);
  button.addEventListener("click", () => {
    stopReplay();
    if (button.getAttribute("aria-pressed") !== "true") selectUpdate(update);
  });
  return button;
});

function selectUpdate(update) {
  const previousStatus = byId("resident-state").dataset.status;
  current = updates.indexOf(update);
  document.querySelectorAll(".replay-track i").forEach((step, index) => {
    step.classList.toggle("reached", index <= current);
  });
  byId("story-position").textContent = "Notice " + (current + 1) + " of " + updates.length + " · " + update.time + " IST";
  if (playback === null) byId("play").textContent = current === updates.length - 1 ? "Replay this incident" : "Continue replay";
  byId("history").hidden = current === updates.length - 1;
  navLinks.forEach(link => {
    const params = new URLSearchParams({ view: link.dataset.view, notice: String(current + 1) });
    if (new URLSearchParams(location.search).get("dataset") === "sample") params.set("dataset", "sample");
    link.href = "?" + params.toString();
  });
  byId("clock").textContent = update.time + " IST";
  byId("claim").textContent = update.sectors.map((state, i) => "Sector " + (i + 2) + " · " + state).join("  /  ");
  byId("incident-title").textContent = view === "neighborhood" ? "Sector " + (selectedSector + 2) : headlines[current];
  for (const key of ["status", "verification", "area", "guidance", "source", "excerpt"]) {
    fields[key].textContent = update[key];
  }
  fields.status.dataset.state = update.state;
  fields.checked.textContent = `${update.time} IST`;
  if (view === "neighborhood") {
    const status = update.sectors[selectedSector];
    fields.status.textContent = status;
    fields.status.dataset.state = status.toLowerCase();
    fields.area.textContent = "Malviya Nagar · Sector " + (selectedSector + 2);
    if (status === "Restored") fields.guidance.textContent = "The selected notice confirms water supply has resumed here.";
  }
  byId("incident-summary").textContent = fields.area.textContent + " · " + fields.status.textContent;
  byId("map-summary").textContent = update.sectors.map((status, i) => "Sector " + (i + 2) + " · " + status).join(" / ");
  byId("timeline-summary").textContent = update.time + " IST · " + update.title;
  byId("guidance-basis").textContent = update.source + " (" + update.time + " IST): “" + update.excerpt + "”";
  sectors.forEach((sector, index) => {
    const status = update.sectors[index];
    sector.dataset.state = status.toLowerCase();
    sector.querySelector("button").setAttribute("aria-pressed", String(selectedSector === index));
    sector.querySelector("strong").textContent = status;
    if (bulletin) {
      const branch = diagramBranches[index];
      branch.dataset.state = status.toLowerCase();
      branch.querySelector("strong").textContent = status;
    }
  });
  showEvidence();
  buttons.forEach((button, index) => {
    button.setAttribute("aria-pressed", String(updates[index] === update));
  });
  if (bulletin) {
    const state = update.sectors[selectedSector];
    const stateLabel = byId("resident-state");
    stateLabel.textContent = current === 2 && state === "Disrupted" ? "Still disrupted" : state;
    stateLabel.dataset.status = state;
    byId("resident-note").textContent = current === 2
      ? (state === "Restored" ? "Water supply has resumed." : "Restoration time is unknown.")
      : (current === 0 ? "Maintenance window: 09:00–13:00 IST." : "The interruption is confirmed in both sectors.");
    byId("resident-source").textContent = "Read " + update.time + " notice";
    residentButtons.forEach((button, index) => button.setAttribute("aria-pressed", String(index === selectedSector)));
    if (previousStatus && previousStatus !== state) animateBulletinUpdate();
  }
  if (view === "operations" && !reducedMotion.matches) {
    updateEffects.forEach(effect => effect.cancel());
    updateEffects = [byId("connector").animate(
      [{ transform: "scaleY(0)" }, { transform: "scaleY(1)" }], { duration: 420, easing: "ease-out" }
    )];
  }
}

function animateBulletinUpdate() {
  updateEffects.forEach(effect => effect.cancel());
  updateEffects = [];
  if (reducedMotion.matches) return;

  const resting = { opacity: 1, transform: "translateY(0)" };
  updateEffects = [byId("resident-state")].map(element =>
    element.animate([{ opacity: 0.55, transform: "translateY(4px)" }, resting], {
      duration: 200,
      easing: "ease-out"
    })
  );
  const restored = [...diagramBranches].find(branch => branch.dataset.state === "restored");
  if (restored) {
    updateEffects.push(restored.querySelector(".flow-pipe").animate(
      [{ backgroundPosition: "100% 0" }, { backgroundPosition: "0 0" }],
      { duration: 900, easing: "ease-out" }
    ));
  }
}

reducedMotion.addEventListener("change", () => {
  if (reducedMotion.matches) updateEffects.forEach(effect => effect.cancel());
});

const requestedNotice = Number(new URLSearchParams(location.search).get("notice"));
byId({ bulletin: "incident-panel", neighborhood: "map-panel", operations: "timeline-panel" }[view]).open = true;
selectUpdate(updates[requestedNotice - 1] || updates.at(-1));
