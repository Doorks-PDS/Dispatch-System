// Two independent scratchpads, retained only while this workshop page is open.
(() => {
  "use strict";
  const plan = [
    ["task", "One task and output", "Draft one section of a new client brief."],
    ["owner", "Decision owner and dates", "Account lead, two weeks starting May 3."],
    ["source", "Allowed sources and limits", "Approved templates only. Exclude client details."],
    ["reviewer", "Who checks and releases?", "A coordinator checks each draft before sharing."],
    ["quality", "First-pass quality test", "Does each draft use the current service terms?"],
    ["stop", "Stop rule and fallback", "If old terms go out, pause and return to manual review."]
  ];
  const change = ["change", "One change to test next", "Add the source date to each draft and rerun the same test."];
  const time = [
    ["count", "Items in each group", 1, 100000, true],
    ["manual", "Manual min / item", 0.01, 10000],
    ["draft", "AI draft min / item", 0, 10000],
    ["check", "Review min / item", 0, 10000],
    ["repairs", "Items repaired", 0, 100000, true],
    ["fix", "Extra min / repair", 0, 10000]
  ];
  const gates = [
    ["target", "Time savings goal (%)", 0, 100],
    ["required", "Passes required", 1, 100000, true],
    ["passed", "First-pass successes", 0, 100000, true]
  ];
  const sample = {
    task: "Draft exhibitor welcome packs for one events team.",
    owner: "Events director · Two-week pilot, decision at the end of week two.",
    source: "Use the approved event schedule. Exclude exhibitor contact information.",
    reviewer: "The events lead checks the schedule and signs off before release.",
    quality: "Each draft must give the correct setup date before review.",
    stop: "If a wrong date reaches an exhibitor, pause and prepare packs manually.",
    change: "Require a schedule reference beside each date. Repeat the test on 40 comparable packs.",
    count: "40", manual: "12", draft: "5", check: "2", repairs: "10", fix: "8",
    target: "20", required: "39", passed: "38", stopped: "no"
  };
  let example = true;
  const demo = { ...sample }, own = {};
  const format = new Intl.NumberFormat("en-US", { maximumFractionDigits: 2 });
  const n = value => format.format(value);
  const field = ([id, label, hint]) => `<label>${label}<textarea name="${id}" rows="3" maxlength="100" placeholder="${hint}"></textarea></label>`;
  const number = ([id, label, min, max, whole]) => `<label>${label}<input name="${id}" type="number" inputmode="${whole ? "numeric" : "decimal"}" min="${min}" max="${max}" step="${whole ? 1 : "0.01"}"></label>`;
  const printField = ([id, label]) => `<div><dt>${label}</dt><dd data-value="${id}"></dd></div>`;
  const stopLabel = "Did the stop rule trigger?";
  const fields = [...time, ...gates];
  const textFields = [...plan, change];

  function evaluate(data) {
    const issues = [], values = {};
    for (const [key, label, min, max, whole] of fields) {
      const value = Number(data[key]);
      if (!data[key]) continue;
      if (!Number.isFinite(value) || value < min || value > max || (whole ? !Number.isInteger(value) : Math.abs(value * 100 - Math.round(value * 100)) > 1e-7)) {
        issues.push([key, `${label} needs ${whole ? "a whole number" : "a number with up to two decimals"} from ${n(min)} to ${n(max)}.`]);
      } else {
        values[key] = value;
      }
    }
    const { count, manual, draft, check, repairs, fix, target, required, passed } = values;
    for (const [key, label] of fields) {
      if (["repairs", "required", "passed"].includes(key) && values[key] > count) {
        issues.push([key, `${label} cannot exceed the ${n(count)} items in the group.`]);
      }
    }
    const stop = data.stopped === "yes";
    const result = {
      issues,
      status: "Set your targets",
      message: "Compare two groups of equal size. Fill in the times, quality counts and stop check to see the result.",
      math: "", delta: ""
    };
    if (issues.length) {
      result.status = "Check your figures";
      result.message = issues[0][1];
    } else if (time.every(([key]) => values[key] !== undefined)) {
      // Integer hundredths of a minute keep exact boundary comparisons stable.
      const units = value => Math.round(value * 100);
      const baseline = count * units(manual);
      const total = count * (units(draft) + units(check)) + repairs * units(fix);
      const savings = baseline - total;
      const pct = Math.abs(savings) * 100 / baseline;
      const pctLabel = pct > 0 && pct < 0.01 ? "under 0.01" : n(pct);
      result.delta = savings === 0 ? "No time saved" : `${n(Math.abs(savings) / 100)} min ${savings > 0 ? "saved" : "added"} (${pctLabel}%)`;
      result.math = `Manual · ${n(count)} × ${n(manual)} = ${n(baseline / 100)} min\nAssisted · ${n(count)} × (${n(draft)} + ${n(check)}) + ${n(repairs)} × ${n(fix)} = ${n(total / 100)} min`;
      if (gates.every(([key]) => values[key] !== undefined) && data.stopped === "no") {
        const budget = Math.floor(baseline * (10000 - units(target)) / 10000);
        const onTime = total <= budget, accurate = passed >= required;
        result.status = onTime && accurate ? "Ready for manager review" : "Revise and retest";
        const gap = `${n(Math.abs(budget - total) / 100)} min`;
        const timeLine = onTime ? `${gap} left in the ${n(budget / 100)} min budget.` : `Cut ${gap} to reach the ${n(budget / 100)} min budget.`;
        const qualityLine = `${n(passed)} of ${n(count)} passed before review. ${accurate ? "Quality target met." : `You need ${n(required - passed)} more to meet the target.`}`;
        result.message = `${timeLine} ${qualityLine}`;
        if (check === 0) {
          result.status = "Account for review";
          result.message += " Budget time for a human check before considering expansion.";
        }
      } else {
        result.status = "Check quality and risk";
        result.message = "Enter both targets, the number passing before review and whether the stop rule triggered.";
      }
    }
    if (stop) {
      result.status = "Pause the pilot";
      result.message = "Use your fallback and flag the issue to the decision owner before restarting." + (issues.length ? " " + issues[0][1] : "");
    }
    return result;
  }

  window.AtlasPilot = function (root) {
    root.innerHTML = `
      <div class="pilot-plan">
        <div class="pilot-screen">
          <div class="pilot-toolbar">
            <div role="group" aria-label="Pilot worksheets">
              <button type="button" data-sheet="example">Worked example</button>
              <button type="button" data-sheet="own">Your plan</button>
            </div>
            <button type="button" data-reset>Reset example</button>
            <button type="button" data-print>Print or save PDF</button>
          </div>
          <p class="pilot-help">Use roles and invented details. Keep private data out. Entries stay in this page until you reload or leave. Print to keep a copy.</p>
          <form autocomplete="off" novalidate>
            <section class="pilot-box">
              <h2>1. Define a small trial</h2>
              <p class="pilot-context"></p>
              <div class="pilot-fields">${plan.map(field).join("")}</div>
            </section>
            <div class="pilot-columns">
              <section class="pilot-box">
                <h2>2. Count the full effort</h2>
                <p>Use equal groups of similar items. Include the usual checks in manual time. Count extra fixes separately, once per repaired item.</p>
                <div class="pilot-fields">${time.map(number).join("")}</div>
                <h2>3. Set the decision rules</h2>
                <p>Agree on both targets before the trial. Count correct first drafts before a reviewer fixes anything.</p>
                <div class="pilot-fields">${gates.map(number).join("")}</div>
                <label class="pilot-stop">${stopLabel}<select name="stopped"><option value="">Choose an answer</option><option value="no">No</option><option value="yes">Yes</option></select></label>
              </section>
              <section class="pilot-box pilot-result">
                <div role="status" aria-live="polite" aria-atomic="true">
                  <h2 data-value="status"></h2>
                  <p data-value="delta"></p>
                  <p data-value="math"></p>
                  <p data-value="message"></p>
                </div>
                ${field(change)}
                <small>These figures cover staff time per batch. Weigh setup, training, tool costs and risks separately before the owner decides.</small>
              </section>
            </div>
          </form>
        </div>
        <section id="pilot-print">
          <strong>ATLAS LEARNING &nbsp; / &nbsp; BUSINESS AI</strong>
          <h2 data-value="title"></h2>
          <dl>${plan.map(printField).join("")}</dl>
          <h3>Time per batch</h3>
          <dl class="pilot-totals">${time.map(printField).join("")}</dl>
          <h3>Decision rules</h3>
          <dl>${gates.map(printField).join("")}${printField(["stopped", stopLabel])}</dl>
          <div class="pilot-verdict">
            <h3 data-value="status"></h3>
            <p data-value="delta"></p><p data-value="math"></p><p data-value="message"></p>
          </div>
          <dl>${printField(change)}${printField(["decision", "Owner’s decision and review date"])}</dl>
          <p>Consider setup, training, tool costs and risk separately. Any expansion requires the owner’s decision.</p>
        </section>
      </div>`;
    const form = root.querySelector("form");
    const controls = [...form.querySelectorAll("[name]")];
    const buttons = [...root.querySelectorAll("[data-sheet]")];
    const reset = root.querySelector("[data-reset]");
    const outputs = [...root.querySelectorAll("[data-value]")];
    const current = () => example ? demo : own;
    function update() {
      const data = current();
      const result = evaluate(data);
      const summary = { ...data, ...result,
        title: example ? "AI pilot plan · Events example" : "AI pilot plan",
        stopped: data.stopped ? (data.stopped === "yes" ? "Yes" : "No") : ""
      };
      for (const input of controls) {
        if (result.issues.some(([name]) => input.name === name)) input.setAttribute("aria-invalid", "true");
        else input.removeAttribute("aria-invalid");
      }
      for (const el of outputs) {
        const value = summary[el.dataset.value] || "";
        if (el.textContent !== value) el.textContent = value;
      }
    }
    function load() {
      for (const button of buttons) button.setAttribute("aria-pressed", String((button.dataset.sheet === "example") === example));
      reset.hidden = !example;
      root.querySelector(".pilot-context").textContent = example
        ? "Try adding one minute to each review. How much would the events team need to save elsewhere?"
        : "Choose a reversible task. Describe the output, who can approve it and what would send the team back to its usual process.";
      for (const input of controls) {
        const value = current()[input.name] || "";
        if (input.name === "stopped") [...input.options].find(option => option.value === value).selected = true;
        else input.value = value;
      }
      update();
    }
    for (const button of buttons) button.addEventListener("click", () => {
      example = button.dataset.sheet === "example";
      load();
    });
    reset.addEventListener("click", () => { Object.assign(demo, sample); load(); });
    root.querySelector("[data-print]").addEventListener("click", () => window.print());
    form.addEventListener("submit", event => event.preventDefault());
    form.addEventListener("input", event => {
      current()[event.target.name] = event.target.value;
      update();
    });
    load();
  };
})();
