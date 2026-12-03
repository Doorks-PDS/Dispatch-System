/* Dimensions entered on the door, frame face and glass sheets use separate datums. */
window.mountPdsTakeoffMeasurements = function (form, onTypeChange) {
  const host = form.querySelector('#pdsTakeoffFields');
  const type = form.elements.takeoff_type;
  const modes = ['Door', 'Frame', 'Glass'];
  const dimensions = {
    Door: [
      ['width', 'Door leaf width', '↔'], ['height', 'Door leaf height', '↕'],
      ['hinge_top', 'Top edge of upper hinge', 'H1'], ['hinge_middle', 'Top edge of middle hinge', 'H2'],
      ['hinge_bottom', 'Top edge of lower hinge', 'H3'], ['lock_center', 'Lock centerline', 'L']
    ],
    Frame: [
      ['frame_width', 'Frame opening width', '↔'], ['frame_height', 'Frame opening height', '↕'],
      ['frame_hinge_top', 'Top edge of upper hinge prep', 'H1'], ['frame_hinge_middle', 'Top edge of middle hinge prep', 'H2'],
      ['frame_hinge_bottom', 'Top edge of lower hinge prep', 'H3'], ['frame_strike_center', 'Strike centerline', 'S']
    ],
    Glass: [['glass_width', 'Glass Width', '↔'], ['glass_height', 'Glass Height', '↕'], ['glass_thickness', 'Glass thickness']]
  };
  const specifications = {
    Door: [['door_thickness', 'Door thickness'], ['handing', 'Handing'], ['swing', 'Swing'],
           ['material', 'Material'], ['finish', 'Finish / color'], ['hardware', 'Hardware / prep']],
    Frame: [['frame_depth', 'Frame depth'], ['depth', 'Opening depth'], ['handing', 'Handing'],
            ['material', 'Material'], ['finish', 'Finish / color'], ['hardware', 'Hardware / prep']],
    Glass: [['glass_type', 'Glass type'], ['glass_tint', 'Tint details'], ['dual_pane', 'Dual pane'],
            ['glass_1_thickness', 'First pane thickness'], ['center_space', 'Airspace'], ['glass_2_thickness', 'Second pane thickness']]
  };
  const legendText = {
    Door: 'Measure down from the top of the door leaf to the top edge of each hinge and the centerline of the lock.',
    Frame: 'Measure down from the underside of the frame head to the top of each hinge prep and the strike centerline.',
    Glass: 'Measure the glass itself, edge to edge. Record the overall thickness of the unit.'
  };
  const element = (tag, cls, text) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (text) el.textContent = text;
    return el;
  };
  const button = (text) => {
    const b = element('button', 'btn', text);
    b.type = 'button';
    return b;
  };
  const tabs = element('div', 'pds-measure-tabs');
  tabs.setAttribute('role', 'group');
  tabs.setAttribute('aria-label', 'Measurement sheet');
  const heading = element('h4', '', 'Opening measurements');
  const diagram = element('section', 'pds649-diagram');
  const legend = element('p', 'hint');
  const elevation = element('div', 'pds649-elevation');
  const stations = element('div', 'pds649-dimensions');
  diagram.append(heading, tabs, legend, elevation, stations);
  const more = element('details', 'pds-takeoff-specs');
  const subtitle = element('summary', '', 'Material and hardware');
  const specs = element('div', 'pds649-dimensions');
  more.append(subtitle, specs);
  host.append(diagram, more);
  const inputs = new Map();
  function field(container, [key, label]) {
    if (inputs.has(key)) return;
    const wrap = element('label');
    const input = element('input', 'input');
    input.name = key;
    input.placeholder = label;
    wrap.append(element('span', '', label), input);
    container.append(wrap);
    inputs.set(key, wrap);
  }
  for (const mode of modes) {
    dimensions[mode].forEach(def => field(stations, def));
    specifications[mode].forEach(def => field(specs, def));
  }
  field(specs, ['quantity', 'Quantity']);
  let mode = 'Door';
  let lastNonGlass = type.value;
  function supports(variant, sheet) {
    return sheet === 'Glass' ? variant === 'Glass' : variant.includes(sheet);
  }
  const buttons = new Map();
  function render(sheet) {
    mode = sheet;
    diagram.dataset.kind = sheet === 'Door' && type.value.includes('Pair') ? 'pair' : sheet.toLowerCase();
    for (const [name, control] of buttons) control.setAttribute('aria-pressed', String(name === sheet));
    legend.textContent = legendText[sheet] + ' Include units.';
    subtitle.textContent = sheet === 'Glass' ? 'Glass specifications and quantity' : 'Material, hardware and quantity';
    const active = new Set([...dimensions[sheet], ...specifications[sheet]].map(([key]) => key));
    active.add('quantity');
    for (const [key, label] of inputs) label.hidden = !active.has(key);
    elevation.replaceChildren();
    for (const [key, label, marker] of dimensions[sheet]) {
      if (!marker) continue;
      const target = button(marker);
      target.dataset.mark = marker;
      target.setAttribute('aria-label', 'Enter ' + label);
      target.onclick = () => form.elements[key].focus();
      elevation.append(target);
    }
    if (sheet !== 'Glass') lastNonGlass = type.value;
  }
  function selectSheet(sheet) {
    if (!supports(type.value, sheet)) {
      if (sheet === 'Glass') type.value = 'Glass';
      else if (supports(lastNonGlass, sheet)) type.value = lastNonGlass;
      else {
        const pair = lastNonGlass.includes('Pair');
        const material = lastNonGlass.includes('Storefront') ? 'Storefront' : 'Hollow Metal';
        const option = Array.from(type.options).find(({value}) => value.includes(material) && value.includes('Pair') === pair &&
          value.includes(sheet) && !value.includes('&'));
        if (option) type.value = option.value;
      }
    }
    onTypeChange();
    render(sheet);
  }
  for (const sheet of modes) {
    const control = button(sheet === 'Frame' ? 'Frame face' : sheet);
    control.onclick = () => selectSheet(sheet);
    buttons.set(sheet, control);
    tabs.append(control);
  }
  function fromType() {
    render(supports(type.value, mode) ? mode : modes.find(sheet => supports(type.value, sheet)));
  }
  type.addEventListener('change', () => { onTypeChange(); fromType(); });
  fromType();
  return {
    fromType,
    values() {
      const result = {measurement_reference: 'hinge_top_edge'};
      for (const sheet of modes.filter(sheet => supports(type.value, sheet))) {
        for (const [key] of [...dimensions[sheet], ...specifications[sheet], ['quantity']]) result[key] = form.elements[key].value;
      }
      return result;
    }
  };
};
