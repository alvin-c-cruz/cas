/* The deposit slip designer (SLIP-NEW, approved 8 Dec 2026, "SN-OK A";
   app-docs/superpowers/specs/2026-12-08-deposit-slip-user-forms-design.md, Revision 1).
   Full access only; the slip page loads it after its own script. The cheque page keeps cd_check_designer.js.

   The layout is kept in mm and points (the HS-10 shape), read from #ppCanvas[data-layout]:
   - HS-1 arrow keys move the selection 0.5 mm, Shift 5 mm, Ctrl 0.1 mm;
   - HS-2 Ctrl/Shift-click adds to the selection, a box dragged round fields selects them, Ctrl+A all, Esc none;
   - HS-3 font in points, 0.5 pt steps from 6 to 16; HS-5 the selection's position typed in mm;
   - HS-6 the account-number boxes move as one group; Alt-click picks one box alone;
   - Rotate joins the X / Y nudge, on paper only, about the slip's top-left;
   - fields outside the slip are outlined in red and listed (RICL-W, measured against the slip, not the sheet).
   Save posts the layout to #ppCanvas[data-save-url]; the server sanitizes it again. */
(function () {
  'use strict';
  var canvas = document.getElementById('ppCanvas');
  var slip = document.getElementById('dsSlip');
  var editBtn = document.getElementById('editLayoutBtn');
  if (!canvas || !slip || !editBtn) return;

  var PX_PER_MM = 96 / 25.4;
  var MM_PER_PT = 25.4 / 72;
  var layout = JSON.parse(canvas.dataset.layout);
  var slipW = parseFloat(slip.dataset.widthMm), slipH = parseFloat(slip.dataset.heightMm);
  var controls = document.getElementById('ppFieldControls');
  var csrf = (document.querySelector('meta[name="csrf-token"]') || {}).content || '';
  var editing = false, selected = [], drag = null, marquee = null;

  function r2(n) { return Math.round(n * 100) / 100; }
  function clamp(n, lo, hi) { return Math.max(lo, Math.min(hi, n)); }
  function els() { return Array.prototype.slice.call(slip.querySelectorAll('.pp-el')); }
  function boxes() { return Array.prototype.slice.call(slip.querySelectorAll('.ds-box')); }
  function isBox(el) { return !!el.dataset.box; }
  function modelOf(el) {
    if (el.dataset.el) return layout.fields[el.dataset.el];
    if (el.dataset.text) return layout.texts.filter(function (t) { return t.id === el.dataset.text; })[0];
    return layout.account_boxes;
  }
  function labelOf(el) { return isBox(el) ? 'Box ' + el.dataset.box : (el.dataset.label || ''); }
  function pos(el) {
    var m = modelOf(el);
    return isBox(el) ? { x: m.xs_mm[+el.dataset.box - 1], top: m.top_mm } : { x: m.x_mm, top: m.top_mm };
  }
  function widthOf(el) { var m = modelOf(el); return isBox(el) ? m.box_width_mm : m.width_mm; }

  function render(el) {
    var m = modelOf(el), p = pos(el);
    el.style.left = p.x + 'mm';
    el.style.top = p.top + 'mm';
    el.style.width = widthOf(el) + 'mm';
    el.style.fontSize = m.font_pt + 'pt';
    el.dataset.pt = m.font_pt;
    el.style.fontWeight = m.bold ? 'bold' : 'normal';
    if (!isBox(el)) el.style.textAlign = m.align;
    el.classList.toggle('pp-field-hidden', !!m.hidden);
  }
  function renderAll() {
    els().forEach(render);
    if (window.dsFitAll) window.dsFitAll();
    checkOffSlip();
  }
  function setPos(el, x, top) {
    x = r2(clamp(x, 0, 215.9)); top = r2(clamp(top, 0, 279.4));
    var m = modelOf(el);
    if (isBox(el)) { m.xs_mm[+el.dataset.box - 1] = x; m.top_mm = top; } else { m.x_mm = x; m.top_mm = top; }
  }
  function moveSelection(dx, dy, starts) {
    starts = starts || selected.map(pos);
    selected.forEach(function (el, i) { setPos(el, starts[i].x + dx, starts[i].top + dy); });
    renderAll();
    buildControls();
  }

  // ---- selection (HS-2, HS-6)
  function paintSelection() {
    els().forEach(function (el) { el.classList.toggle('ds-selected', selected.indexOf(el) >= 0); });
    buildControls();
  }
  function select(list, add) {
    if (!add) selected = [];
    list.forEach(function (el) {
      var at = selected.indexOf(el);
      if (add && at >= 0 && list.length === 1) selected.splice(at, 1);
      else if (at < 0) selected.push(el);
    });
    paintSelection();
  }
  function pickFor(el, alt) { return isBox(el) && !alt ? boxes() : [el]; }

  // ---- off the slip (RICL-W against the slip's outline)
  var bar = document.createElement('div');
  bar.className = 'pp-off-page';
  bar.setAttribute('role', 'status');
  document.body.appendChild(bar);
  function checkOffSlip() {
    var out = [];
    els().forEach(function (el) {
      var m = modelOf(el), p = pos(el), off = false;
      if (!m.hidden) {
        var right = p.x + widthOf(el), bottom = p.top + m.font_pt * MM_PER_PT;
        off = p.x < 0 || p.top < 0 || right > slipW + 0.01 || bottom > slipH + 0.01;
      }
      if (off) { el.setAttribute('data-pp-off', ''); out.push(labelOf(el)); } else el.removeAttribute('data-pp-off');
    });
    bar.textContent = out.length ? ('Outside the slip (' + slipW + ' × ' + slipH + ' mm): ' + out.join(', ') +
      '. Move them in, or they print off the slip.') : '';
    bar.classList.toggle('pp-show', editing && out.length > 0);
    return out;
  }

  // ---- the controls for the selection (HS-3, HS-5)
  function input(label, value, step, onchange, attrs) {
    var wrap = document.createElement('label');
    wrap.textContent = label + ' ';
    var i = document.createElement('input');
    i.type = 'number'; i.step = step; i.value = value; i.style.width = '5.5em';
    Object.keys(attrs || {}).forEach(function (k) { i.setAttribute(k, attrs[k]); });
    i.addEventListener('change', function () { var v = parseFloat(i.value); if (!isNaN(v)) onchange(v); });
    wrap.appendChild(i);
    return wrap;
  }
  function button(text, title, onclick, id) {
    var b = document.createElement('button');
    b.type = 'button'; b.textContent = text; b.title = title; if (id) b.id = id;
    b.addEventListener('click', onclick);
    return b;
  }
  function models() {
    var seen = [];
    selected.forEach(function (el) { var m = modelOf(el); if (seen.indexOf(m) < 0) seen.push(m); });
    return seen;
  }
  function changeFont(delta) {
    models().forEach(function (m) { m.font_pt = clamp(Math.round((m.font_pt + delta) * 2) / 2, 6, 16); });
    renderAll(); buildControls();
  }
  function buildControls() {
    if (!controls) return;
    controls.innerHTML = '';
    controls.classList.toggle('pp-show', editing);
    if (!editing) return;
    if (!selected.length) {
      controls.textContent = 'Click a field to select it; Ctrl-click for more, or drag a box round them; Ctrl+A for all. ' +
        'Arrow keys move 0.5 mm (Shift 5 mm, Ctrl 0.1 mm). The account-number boxes move together; Alt-click one box alone.';
      return;
    }
    var first = selected[0], p = pos(first), m = modelOf(first);
    var title = document.createElement('strong');
    title.id = 'dsSelectionLabel';
    title.textContent = selected.length === 1 ? labelOf(first) :
      (selected.every(isBox) && selected.length === boxes().length ? 'Account-number boxes' : selected.length + ' selected');
    controls.appendChild(title);
    controls.appendChild(input('X (mm)', p.x, '0.1', function (v) { moveSelection(v - p.x, 0); }, { id: 'dsSelX' }));
    controls.appendChild(input('Top (mm)', p.top, '0.1', function (v) { moveSelection(0, v - p.top); }, { id: 'dsSelTop' }));
    controls.appendChild(input(isBox(first) ? 'Box width (mm)' : 'Width (mm)', widthOf(first), '0.1', function (v) {
      models().forEach(function (mm) {
        if (mm === layout.account_boxes) mm.box_width_mm = r2(clamp(v, 2, 15)); else mm.width_mm = r2(clamp(v, 2, 215.9));
      });
      renderAll(); buildControls();
    }, { id: 'dsSelWidth' }));
    controls.appendChild(button('A−', 'Smaller by 0.5 pt', function () { changeFont(-0.5); }, 'dsFontDown'));
    var pt = document.createElement('span'); pt.id = 'dsFontPt'; pt.textContent = m.font_pt + ' pt';
    controls.appendChild(pt);
    controls.appendChild(button('A+', 'Larger by 0.5 pt', function () { changeFont(0.5); }, 'dsFontUp'));
    [['bold', 'Bold'], ['hidden', 'Hidden']].forEach(function (pair) {
      var l = document.createElement('label'), c = document.createElement('input');
      c.type = 'checkbox'; c.checked = !!m[pair[0]];
      c.addEventListener('change', function () { models().forEach(function (mm) { mm[pair[0]] = c.checked; }); renderAll(); });
      l.appendChild(c); l.appendChild(document.createTextNode(' ' + pair[1]));
      controls.appendChild(l);
    });
    if (!isBox(first)) {
      var sel = document.createElement('select');
      sel.id = 'dsSelAlign'; sel.title = 'Where the text sits in its box';
      ['left', 'center', 'right'].forEach(function (a) {
        var o = document.createElement('option'); o.value = a; o.textContent = a.charAt(0).toUpperCase() + a.slice(1);
        o.selected = m.align === a; sel.appendChild(o);
      });
      sel.addEventListener('change', function () {
        models().forEach(function (mm) { if (mm !== layout.account_boxes) mm.align = sel.value; }); renderAll();
      });
      controls.appendChild(sel);
    }
  }

  // ---- mouse: select, drag, marquee
  canvas.addEventListener('mousedown', function (e) {
    if (!editing || e.button !== 0) return;
    var el = e.target.closest('.pp-el');
    if (el && slip.contains(el)) {
      e.preventDefault();
      var add = e.ctrlKey || e.metaKey || e.shiftKey;
      var group = pickFor(el, e.altKey);
      if (add) select(group, true);
      else if (selected.indexOf(el) < 0 || e.altKey) select(group, false);
      if (selected.indexOf(el) >= 0) drag = { x: e.clientX, y: e.clientY, starts: selected.map(pos) };
      return;
    }
    var r = canvas.getBoundingClientRect();
    marquee = { x: e.clientX, y: e.clientY, add: e.ctrlKey || e.metaKey || e.shiftKey, box: document.createElement('div') };
    marquee.box.className = 'ds-marquee';
    marquee.box.style.left = (e.clientX - r.left) + 'px'; marquee.box.style.top = (e.clientY - r.top) + 'px';
    canvas.appendChild(marquee.box);
  });
  document.addEventListener('mousemove', function (e) {
    if (drag) {
      moveSelection((e.clientX - drag.x) / PX_PER_MM, (e.clientY - drag.y) / PX_PER_MM, drag.starts);
    } else if (marquee) {
      var r = canvas.getBoundingClientRect();
      var x1 = Math.min(marquee.x, e.clientX), y1 = Math.min(marquee.y, e.clientY);
      marquee.box.style.left = (x1 - r.left) + 'px'; marquee.box.style.top = (y1 - r.top) + 'px';
      marquee.box.style.width = Math.abs(e.clientX - marquee.x) + 'px';
      marquee.box.style.height = Math.abs(e.clientY - marquee.y) + 'px';
    }
  });
  document.addEventListener('mouseup', function () {
    if (marquee) {
      var m = marquee.box.getBoundingClientRect();
      var hit = els().filter(function (el) {
        var b = el.getBoundingClientRect();
        return b.right > m.left && b.left < m.right && b.bottom > m.top && b.top < m.bottom && b.width > 0;
      });
      marquee.box.remove();
      if (hit.length || !marquee.add) select(hit, marquee.add);
      marquee = null;
    }
    drag = null;
  });

  // ---- keys (HS-1, HS-2)
  document.addEventListener('keydown', function (e) {
    if (!editing) return;
    var t = e.target.tagName;
    if (t === 'INPUT' || t === 'SELECT' || t === 'TEXTAREA') return;
    if ((e.ctrlKey || e.metaKey) && (e.key === 'a' || e.key === 'A')) {
      e.preventDefault(); select(els().filter(function (el) { return !modelOf(el).hidden; }), false); return;
    }
    if (e.key === 'Escape') { select([], false); return; }
    var step = (e.ctrlKey || e.metaKey) ? 0.1 : (e.shiftKey ? 5 : 0.5);
    var d = { ArrowLeft: [-step, 0], ArrowRight: [step, 0], ArrowUp: [0, -step], ArrowDown: [0, step] }[e.key];
    if (d && selected.length) { e.preventDefault(); moveSelection(d[0], d[1]); }
  });

  // ---- the page-wide settings: font, date format, nudge with Rotate
  var nudgeInputs = { x_mm: 'dsNudgeX', y_mm: 'dsNudgeY', rotate_deg: 'dsNudgeR' };
  var nudgeLimits = { x_mm: 20, y_mm: 20, rotate_deg: 3 };
  var cssVar = { x_mm: ['--ds-dx', 'mm'], y_mm: ['--ds-dy', 'mm'], rotate_deg: ['--ds-rot', 'deg'] };
  Object.keys(nudgeInputs).forEach(function (k) {
    var i = document.getElementById(nudgeInputs[k]);
    if (!i) return;
    i.addEventListener('change', function () {
      var v = parseFloat(i.value);
      v = isNaN(v) ? 0 : r2(clamp(v, -nudgeLimits[k], nudgeLimits[k]));
      i.value = v; layout.page.nudge[k] = v;
      slip.style.setProperty(cssVar[k][0], v + cssVar[k][1]);
    });
  });
  var fontSel = document.getElementById('ppFontFamily');
  if (fontSel) fontSel.addEventListener('change', function () {
    layout.page.fontFamily = fontSel.value; document.body.style.fontFamily = fontSel.value; renderAll();
  });
  var dateSel = document.getElementById('ppDateFormat');
  if (dateSel) dateSel.addEventListener('change', function () { layout.dateFormat = dateSel.value; });

  // ---- edit mode and save
  var cancelBtn = button('Cancel', 'Leave without saving', function () { location.reload(); }, 'dsCancelLayout');
  cancelBtn.className = 'btn btn-close'; cancelBtn.style.display = 'none';
  editBtn.parentNode.insertBefore(cancelBtn, editBtn.nextSibling);
  var status = document.createElement('span');
  status.id = 'dsLayoutStatus'; status.className = 'hint';
  cancelBtn.parentNode.insertBefore(status, cancelBtn.nextSibling);
  function setEditing(on) {
    editing = on;
    canvas.classList.toggle('pp-editing', on);
    editBtn.textContent = on ? 'Save Layout' : 'Edit Layout';
    cancelBtn.style.display = on ? '' : 'none';
    ['ppFontFamily', 'ppDateFormat', 'dsNudgeWrap'].forEach(function (id) {
      var n = document.getElementById(id); if (n) n.style.display = on ? '' : 'none';
    });
    if (!on) select([], false); else buildControls();
    checkOffSlip();
  }
  function save() {
    editBtn.disabled = true;
    fetch(canvas.dataset.saveUrl, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf },
      body: JSON.stringify(layout)
    }).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    }).then(function (d) {
      layout = d.layout; canvas.dataset.layout = JSON.stringify(layout);
      renderAll(); setEditing(false);
      status.textContent = 'Layout saved.';
    }).catch(function (e) {
      status.textContent = 'Not saved: ' + e.message + '. Try again.';
    }).then(function () { editBtn.disabled = false; });
  }
  editBtn.addEventListener('click', function () { if (editing) save(); else setEditing(true); });

  var style = document.createElement('style');
  style.textContent =
    '.pp-canvas.pp-editing .pp-el.ds-selected { outline: 2px solid #1565c0 !important; background: rgba(21,101,192,.08); }' +
    '.ds-marquee { position: absolute; border: 1px dashed #1565c0; background: rgba(21,101,192,.06); pointer-events: none; }' +
    '@media screen { #ppCanvas [data-pp-off] { outline: 2px solid #c62828 !important; } }' +
    '.pp-off-page { display: none; position: fixed; left: 50%; bottom: 12px; transform: translateX(-50%); z-index: 1900;' +
    ' max-width: 90vw; padding: 8px 14px; border: 1px solid #c62828; border-radius: 4px; background: #fdecea; color: #b71c1c;' +
    ' font: 13px/1.4 system-ui, sans-serif; pointer-events: none; } .pp-off-page.pp-show { display: block; }' +
    '@media print { .pp-off-page, .ds-marquee { display: none !important; } }';
  document.head.appendChild(style);

  window.dsDesigner = { layout: function () { return layout; }, offSlip: checkOffSlip, selection: function () {
    return selected.map(labelOf); } };
})();
