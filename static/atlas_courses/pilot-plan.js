// Two independent scratchpads, retained only while this workshop page is open.
(() => {
  "use strict";
  const L = window.AtlasLanguage;
  let example = true;
  const demo = {}, own = {};
  window.AtlasPilot = function (root, locale = 'en') {
    const {plan:labels, hint, sample, math:m, tool} = L.ui(locale);
    const {escape:esc, format:msg} = L;
    const t = L.labels(L.ui(locale),'tool');
    const plan = ['task','owner','source','reviewer','quality','stop'].map(id =>
      [id,labels[id],hint[id]]);
    const change = ['change',labels.change,hint.change];
    const time = [
      ["count", labels.count, 1, 100000, true],
      ["manual", labels.manual, 0.01, 10000],
      ["draft", labels.draft, 0, 10000],
      ["check", labels.check, 0, 10000],
      ["repairs", labels.repairs, 0, 100000, true],
      ["fix", labels.fix, 0, 10000]
    ];
    const gates = [
      ["target", labels.target, 0, 100],
      ["required", labels.required, 1, 100000, true],
      ["passed", labels.passed, 0, 100000, true]
    ];
    const preset = {
      ...sample, count:"40", manual:"12", draft:"5", check:"2", repairs:"10",
      fix:"8", target:"20", required:"39", passed:"38", stopped:"no"
    };
    // Only store fields that the participant edits. Untouched example text follows the language.
    const format = new Intl.NumberFormat(locale,{maximumFractionDigits:2,numberingSystem:"latn"});
    const n = value => format.format(value);
    const field = ([id, label, hint]) => `<label>${esc(label)}<textarea name="${id}" rows="3" maxlength="180" dir="auto" placeholder="${esc(hint)}"></textarea></label>`;
    const number = ([id, label, min, max, whole]) => `<label>${esc(label)}<input name="${id}" type="number" dir="ltr" inputmode="${whole ? "numeric" : "decimal"}" min="${min}" max="${max}" step="${whole ? 1 : "0.01"}"></label>`;
    const printField = ([id, label]) => `<div><dt>${esc(label)}</dt><dd data-value="${id}"></dd></div>`;
    const stopLabel = esc(labels.stopped);
    const fields = [...time, ...gates];
    const textFields = [...plan, change];

    function evaluate(data) {
      const issues = [], values = {};
      for (const [key, label, min, max, whole] of fields) {
        const value = Number(data[key]);
        if (!data[key]) continue;
        if (!Number.isFinite(value) || value < min || value > max || (whole ? !Number.isInteger(value) : Math.abs(value * 100 - Math.round(value * 100)) > 1e-7)) {
          issues.push([key, msg(whole ? m.whole : m.range,label,n(min),n(max))]);
        } else {
          values[key] = value;
        }
      }
      const { count, manual, draft, check, repairs, fix, target, required, passed } = values;
      for (const [key, label] of fields) {
        if (["repairs", "required", "passed"].includes(key) && values[key] > count) {
          issues.push([key, msg(m.max,label,n(count))]);
        }
      }
      const stop = data.stopped === "yes";
      const result = {
        issues,
        status: m.targets,
        message: m.input,
        math: "", delta: ""
      };
      if (issues.length) {
        result.status = m.invalid;
        result.message = issues[0][1];
      } else if (time.every(([key]) => values[key] !== undefined)) {
        // Integer hundredths of a minute keep exact boundary comparisons stable.
        const units = value => Math.round(value * 100);
        const baseline = count * units(manual);
        const total = count * (units(draft) + units(check)) + repairs * units(fix);
        const savings = baseline - total;
        const pct = Math.abs(savings) * 100 / baseline;
        const pctLabel = pct > 0 && pct < 0.01 ? m.under : n(pct);
        result.delta = savings === 0 ? m.same : msg(savings > 0 ? m.saved : m.added, n(Math.abs(savings)/100),pctLabel);
        const expression = raw => locale === 'ar' ? '\u2066' + raw + '\u2069' : raw;
        const baselineLine = expression(`${n(count)} × ${n(manual)} = ${n(baseline / 100)}`);
        const assistedLine = expression(`${n(count)} × (${n(draft)} + ${n(check)}) + ${n(repairs)} × ${n(fix)} = ${n(total / 100)}`);
        const unit = L.ui(locale).header.min;
        result.math = `${m.manual} · ${baselineLine} ${unit}\n${m.assisted} · ${assistedLine} ${unit}`;
        if (gates.every(([key]) => values[key] !== undefined) && data.stopped === "no") {
          const budget = Math.floor(baseline * (10000 - units(target)) / 10000);
          const onTime = total <= budget, accurate = passed >= required;
          result.status = onTime && accurate ? m.ready : m.revise;
          const gap = n(Math.abs(budget-total)/100);
          const timeLine = msg(onTime ? m.left : m.cut,gap,n(budget/100));
          const qualityLine = msg(m.passed,n(passed),n(count)) + ' ' + (accurate ? m.met : msg(m.need,n(required-passed)));
          result.message = `${timeLine} ${qualityLine}`;
          if (check === 0) {
            result.status = m.review;
            result.message += " " + m.allow;
          }
        } else {
          result.status = m.risk;
          result.message = m.missing;
        }
      }
      if (stop) {
        result.status = m.pause;
        result.message = m.fallback + (issues.length ? " " + issues[0][1] : "");
      }
      return result;
    }

    root.innerHTML = `
      <div class="pilot-plan">
        <div class="pilot-screen">
          <div class="pilot-toolbar">
            <div role="group" aria-label="${t.sheets}">
              <button type="button" data-sheet="example">${t.example}</button>
              <button type="button" data-sheet="own">${t.own}</button>
            </div>
            <button type="button" data-reset>${t.reset}</button>
            <button type="button" data-print>${t.print}</button>
          </div>
          <p class="pilot-help">${t.help}</p>
          <form autocomplete="off" novalidate>
            <section class="pilot-box">
              <h2>1. ${t.define}</h2>
              <p class="pilot-context"></p>
              <div class="pilot-fields">${plan.map(field).join("")}</div>
            </section>
            <div class="pilot-columns">
              <section class="pilot-box">
                <h2>2. ${t.effort}</h2>
                <p>${t.equal}</p>
                <div class="pilot-fields">${time.map(number).join("")}</div>
                <h2>3. ${t.criteria}</h2>
                <p>${t.agree}</p>
                <div class="pilot-fields">${gates.map(number).join("")}</div>
                <label class="pilot-stop">${stopLabel}<select name="stopped"><option value="">${t.choose}</option><option value="no">${t.no}</option><option value="yes">${t.yes}</option></select></label>
              </section>
              <section class="pilot-box pilot-result">
                <div role="status" aria-live="polite" aria-atomic="true">
                  <h2 data-value="status"></h2>
                  <p data-value="delta"></p>
                  <p data-value="math"></p>
                  <p data-value="message"></p>
                </div>
                ${field(change)}
                <small>${t.costs}</small>
              </section>
            </div>
          </form>
        </div>
        <section id="pilot-print">
          <strong>ATLAS LEARNING &nbsp; / &nbsp; ${t.name}</strong>
          <h2 data-value="title"></h2>
          <dl>${plan.map(printField).join("")}</dl>
          <h3>${t.time}</h3>
          <dl class="pilot-totals">${time.map(printField).join("")}</dl>
          <h3>${t.rules}</h3>
          <dl>${gates.map(printField).join("")}${printField(["stopped", stopLabel])}</dl>
          <div class="pilot-verdict">
            <h3 data-value="status"></h3>
            <p data-value="delta"></p><p data-value="math"></p><p data-value="message"></p>
          </div>
          <dl>${printField(change)}${printField(["decision", tool.signoff])}</dl>
          <p>${t.caution}</p>
        </section>
      </div>`;
    const form = root.querySelector("form");
    const controls = [...form.querySelectorAll("[name]")];
    const buttons = [...root.querySelectorAll("[data-sheet]")];
    const reset = root.querySelector("[data-reset]");
    const outputs = [...root.querySelectorAll("[data-value]")];
    const current = () => example ? {...preset, ...demo} : own;
    function update() {
      const data = current();
      const result = evaluate(data);
      const summary = { ...data, ...result,
        title: example ? tool.event : tool.title,
        stopped: data.stopped ? (data.stopped === "yes" ? tool.yes : tool.no) : ""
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
        ? tool.challenge
        : tool.reversible;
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
    reset.addEventListener("click", () => { for (const key of Object.keys(demo)) delete demo[key]; load(); });
    root.querySelector("[data-print]").addEventListener("click", () => window.print());
    form.addEventListener("submit", event => event.preventDefault());
    form.addEventListener("input", event => {
      (example ? demo : own)[event.target.name] = event.target.value;
      update();
    });
    load();
  };
})();
