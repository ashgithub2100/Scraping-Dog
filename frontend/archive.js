function displayArchive() {
  if (new URLSearchParams(location.search).get("dataset") === "sample") return;
  document.body.classList.add("archive-view");
  const archive = document.getElementById("archive");
  archive.hidden = false;
  const date = new Intl.DateTimeFormat("en-IN", {
    dateStyle: "medium", timeStyle: "short", timeZone: "Asia/Kolkata",
  });
  const stamp = value => date.format(new Date(value)) + " IST";
  document.querySelector(".demo").textContent = "Recorded Jaipur reports";
  document.getElementById("concept-description").textContent = "Archive as of " + stamp(jaipurReports.asOf);
  document.getElementById("data-note").textContent = "Source articles retrieved on 30 November 2026. Incident descriptions were labeled by hand.";
  const datasetSwitch = document.getElementById("dataset-switch");
  datasetSwitch.href = "?view=" + view + "&dataset=sample";
  datasetSwitch.textContent = "Open fictional water-supply replay";
  document.querySelectorAll(".comparison a").forEach(a => { a.href = "?view=" + a.dataset.view; });
  const filter = document.getElementById("report-filter");
  const list = document.getElementById("report-list");
  const category = report => report.category === "electricity_outage" ? "Electricity" : "Traffic";
  const publisher = report => new URL(report.url).hostname.replace(/^www\./, "");
  const values = report => view === "neighborhood" ? report.areas : [view === "operations" ? publisher(report) : category(report)];
  const label = {bulletin: "categories", neighborhood: "areas", operations: "publishers"}[view];
  filter.add(new Option("All " + label, ""));
  for (const name of [...new Set(jaipurReports.reports.flatMap(values))].sort()) filter.add(new Option(name, name));
  function render() {
    list.replaceChildren();
    for (const report of jaipurReports.reports.filter(r => !filter.value || values(r).includes(filter.value))) {
      const card = document.createElement("details");
      card.className = "card";
      card.open = !list.children.length;
      const summary = document.createElement("summary");
      const heading = document.createElement("strong");
      heading.textContent = report.description;
      const meta = document.createElement("span");
      meta.textContent = category(report) + " · " + publisher(report) + " · Published " + stamp(report.published);
      summary.append(heading, meta);
      const areas = document.createElement("p");
      areas.textContent = "Reported areas · " + report.areas.join(", ");
      const schedule = document.createElement("p");
      schedule.textContent = "Reported window · " + stamp(report.start)
        + (report.end ? " – " + stamp(report.end) : "");
      const quote = document.createElement("blockquote");
      quote.textContent = report.quote;
      const link = document.createElement("a");
      link.href = report.url;
      link.textContent = report.title;
      card.append(summary, areas, schedule, quote, link);
      list.append(card);
    }
  }
  filter.addEventListener("change", render);
  render();
}
displayArchive();
