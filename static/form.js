import { S, call, h, icon, text, display, isNum, spec, matches, guard, toast, ask, popup, closeMenu, url, go, doAction, fmtMoney } from './core.js';

// ช่องเลือกข้อมูลที่เชื่อมโยง พร้อมค้นหาและสร้างใหม่
function many2one(f, value, onpick, label) {
  let cur = value, items = [], active = -1, timer, menu, token = 0, typing = false;
  const co = S.info.models[f.comodel];
  const inp = h('input', { type: 'text', value: cur ? cur[1] : '', autocomplete: 'off', role: 'combobox', 'aria-label': label, 'aria-expanded': 'false', placeholder: co ? 'ค้นหา…' : '' });
  const pick = (v) => { cur = v; inp.value = v ? v[1] : ''; hide(); onpick(v); };
  const hide = () => { token++; typing = false; clearTimeout(timer); if (menu?.isConnected) closeMenu(); menu = null; inp.setAttribute('aria-expanded', 'false'); };
  const paint = () => menu?.querySelectorAll('.opt').forEach((o, i) => o.classList.toggle('on', i === active));
  const show = async (term) => {
    const me = ++token;
    const res = await guard(() => call(f.comodel, 'name_search', { term, domain: f.domain }));
    if (!res || me !== token || document.activeElement !== inp) return;
    typing = false;
    items = res.map((v) => ({ label: v[1], run: () => pick(v) }));
    if (term && co?.can.c && co.fields.name && !res.some((v) => v[1] === term)) {
      items.push({ label: `+ สร้าง “${term}”`, run: () => guard(async () => {
        hide();
        // เปิดธงที่ช่องนี้กรองไว้ เช่น เป็นผู้ขาย เพื่อให้รายการใหม่ค้นเจอภายหลัง
        const preset = Object.fromEntries((f.domain || []).filter((d) => d[1] === '=').map((d) => [d[0], d[2]]));
        const id = await call(f.comodel, 'save', { vals: { ...preset, name: term } });
        pick([id, term]);
      }) });
    }
    active = term ? 0 : -1;
    menu = popup(inp, items.length ? items.map((it) => h('button', { class: 'opt', type: 'button', tabindex: -1, onmousedown: (e) => { e.preventDefault(); it.run(); } }, it.label)) : h('div', { class: 'opt muted' }, 'ไม่พบข้อมูล'));
    inp.setAttribute('aria-expanded', 'true');
    paint();
  };
  const opened = () => !!menu?.isConnected;       // คลิกที่อื่นหรือเลื่อนหน้าปิดรายการจากภายนอกได้
  inp.addEventListener('focus', () => { inp.select(); show(''); });
  inp.addEventListener('click', () => { if (!opened()) show(''); });
  inp.addEventListener('input', () => { token++; typing = true; clearTimeout(timer); timer = setTimeout(() => show(inp.value.trim()), 180); });
  inp.addEventListener('keydown', async (e) => {
    if (e.key === 'Enter' && typing) {            // รายการบนจอยังเป็นของคำค้นก่อนหน้า รอผลใหม่ก่อนเลือก
      e.preventDefault(); clearTimeout(timer);
      await show(inp.value.trim());
      if (!typing && opened()) items[active]?.run();
      return;
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      if (!opened()) { show(''); return; }
      active = (active + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % (items.length || 1); paint();
    } else if (e.key === 'Enter' && opened() && items[active]) { e.preventDefault(); items[active].run(); } else if (e.key === 'Escape') { inp.value = cur ? cur[1] : ''; hide(); }
  });
  inp.addEventListener('blur', () => { hide(); if (!inp.value.trim() && cur) pick(null); else inp.value = cur ? cur[1] : ''; });
  inp.setValue = (v) => { cur = v; inp.value = v ? v[1] : ''; };
  return inp;
}

// ป้ายหลายค่า: เลือกเพิ่มทีละอัน กด × เพื่อเอาออก
function many2many(f, value, onchange, label) {
  let cur = value || [];
  const chips = h('span', { class: 'chips' });
  const set = (v) => { cur = v; paint(); onchange(cur); };
  const paint = () => chips.replaceChildren(...cur.map((x) => h('span', { class: 'facet' }, x[1], h('button', { type: 'button', 'aria-label': 'เอา ' + x[1] + ' ออก', onclick: () => set(cur.filter((y) => y !== x)) }, '×'))));
  const inp = many2one(f, null, (v) => { if (!v) return; inp.setValue(null); if (!cur.some((x) => x[0] === v[0])) set([...cur, v]); }, label);
  paint();
  const el = h('span', { class: 'm2m' }, chips, inp);
  el.setValue = (v) => { cur = v || []; paint(); };
  return el;
}

export function editor(f, value, onchange, label = f.string) {
  let el;
  const base = { 'aria-label': label, 'aria-required': f.required ? 'true' : null };
  if (f.type === 'many2one') return many2one(f, value, onchange, label);
  if (f.type === 'many2many') return many2many(f, value, onchange, label);
  const emit = onchange;
  onchange = (v) => { if (!el.validity.badInput) emit(v); };     // ค่าที่พิมพ์ค้างไม่ครบ ไม่ใช่การล้างค่า
  if (f.type === 'boolean') el = h('input', { ...base, type: 'checkbox', checked: !!value, onchange: () => onchange(el.checked) });
  else if (f.type === 'selection') el = h('select', { ...base, onchange: () => onchange(el.value || null) }, f.required ? null : h('option', { value: '' }, ''), f.options.map(([v, l]) => h('option', { value: v }, l)));
  else if (f.type === 'text') el = h('textarea', { ...base, rows: 4, onchange: () => onchange(el.value) });
  else if (isNum(f)) el = h('input', { ...base, class: 'num', type: 'number', step: 'any', onfocus: () => el.select(), onchange: () => onchange(el.value === '' ? 0 : Number(el.value)) });
  else el = h('input', { ...base, type: { date: 'date', datetime: 'datetime-local', password: 'password' }[f.type] || 'text', autocomplete: f.type === 'password' ? 'new-password' : 'off', onchange: () => onchange(el.value) });
  el.setValue = (v) => { if (f.type === 'boolean') el.checked = !!v; else if (f.type === 'datetime') el.value = (v || '').slice(0, 16).replace(' ', 'T'); else el.value = v ?? (isNum(f) ? 0 : ''); };
  el.setValue(value);
  return el;
}

const plain = (f, v) => (f.type === 'many2many' ? (v || []).map((x) => x[0]) : f.type === 'many2one' ? (Array.isArray(v) ? v[0] : v || null) : v);

export async function formPage(root, r, crumbs, setTitle, setGuard) {
  const { model } = r;
  const meta = S.info.models[model];
  if (!meta?.views.form) throw new Error('คุณไม่มีสิทธิ์ดูหน้านี้');
  const { fields } = meta;
  const v = meta.views.form;
  let id = r.id || null, rec, dirty = new Set(), lines = {}, chain, tab = 0, saving = false;
  const page = h('div', { class: 'form-page' });
  const bar = h('div', { class: 'row' });
  root.append(h('div', { class: 'control' }, h('div', { class: 'row grow' }, crumbs, bar)), page);

  async function load() {
    rec = id ? await call(model, 'form_read', { ids: [id] }) : { ...(await call(model, 'default_get', { defaults: r.defaults })) };
    for (const [n, f] of Object.entries(fields)) if (rec[n] === undefined) rec[n] = ['one2many', 'many2many'].includes(f.type) ? [] : f.type === 'boolean' ? false : isNum(f) ? 0 : null;
    dirty = new Set();
    lines = {};
    chain = Promise.resolve();
    for (const [n, f] of Object.entries(fields)) if (f.type === 'one2many') lines[n] = (rec[n] || []).map((x) => ({ id: x.id, vals: { ...x }, dirty: new Set() }));
    draw();
  }
  const isDirty = () => dirty.size > 0 || Object.values(lines).some((ls) => ls.some((l) => l.gone || l.dirty.size || !l.id));
  const locked = () => !!rec._locked;
  const editable = (n) => { const f = fields[n]; return !locked() && !f.readonly && !(f.createOnly && id) && !rec._readonly?.includes(n) && (id ? meta.can.w : meta.can.c); };

  function drawBar() {
    const d = isDirty() || !id;
    bar.replaceChildren(...(d && !locked() ? [h('button', { class: 'btn primary', onclick: () => guard(async () => { if (await save()) toast('บันทึกแล้ว'); }) }, 'บันทึก'),
      h('button', { class: 'btn', onclick: () => guard(async () => { if (id) return load(); dirty.clear(); lines = {}; return history.back(); }) }, 'ทิ้งการแก้ไข')] : []),
    ...(id ? [v.print && matches(v.print, rec) ? h('button', { class: 'btn', onclick: () => go(url('print', model, { id })) }, icon('print', 16), 'พิมพ์') : '',
      meta.can.c && !meta.views.no_copy ? h('button', { class: 'btn', onclick: () => guard(async () => { if (isDirty() && !(await save())) return; const n = await call(model, 'copy', { ids: [id] }); toast('ทำสำเนาแล้ว'); go(url('form', model, { id: n })); }) }, 'ทำสำเนา') : '',
      meta.can.d && !locked() ? h('button', { class: 'btn', onclick: () => guard(async () => {
        if (!(await ask('ลบรายการนี้ถาวร? กู้คืนไม่ได้', 'ลบ'))) return;
        await call(model, 'unlink', { ids: [id] }); dirty.clear(); lines = {}; toast('ลบแล้ว'); history.back();
      }) }, 'ลบ') : ''] : []));
  }

  const refs = {};
  async function changed(n, val) {
    rec[n] = val; dirty.add(n); drawBar();
    if (!['many2one', 'date', 'selection'].includes(fields[n].type)) return;
    chain = chain.then(() => guard(async () => {
      const vals = Object.fromEntries(Object.entries(fields).filter(([, f]) => f.type !== 'one2many').map(([k]) => [k, rec[k]]));
      for (const [k, x] of Object.entries(await call(model, 'onchange', { vals, field: n }))) { rec[k] = x; if (!fields[k].readonly) dirty.add(k); refs[k]?.setValue(x); }
    }));
  }

  function save() {
    if (saving) return Promise.resolve(false);
    document.activeElement?.blur?.(); // ให้ช่องที่กำลังพิมพ์ส่งค่าก่อน
    if ([...root.querySelectorAll('input')].some((e) => e.validity.badInput)) return Promise.reject(new Error('มีช่องวันที่ เวลา หรือตัวเลขที่กรอกไม่ครบ'));
    saving = true;
    return (async () => {
      await chain;
      const vals = {};
      for (const [n, f] of Object.entries(fields)) {
        if (f.type === 'one2many') {
          const cmds = [];
          const lf = S.info.models[f.comodel]?.fields;
          for (const l of lines[n] || []) {
            if (l.gone) { if (l.id) cmds.push([2, l.id]); continue; }
            const names = Object.keys(l.vals).filter((k) => lf[k] && !lf[k].readonly && lf[k].type !== 'one2many' && k !== f.inverse && (l.id ? l.dirty.has(k) : true));
            if (l.id && !names.length) continue;
            const x = Object.fromEntries(names.map((k) => [k, plain(lf[k], l.vals[k])]));
            cmds.push(l.id ? [1, l.id, x] : [0, 0, x]);
          }
          if (cmds.length) vals[n] = cmds;
        } else if (!f.readonly && (id ? dirty.has(n) && !f.createOnly : true)) vals[n] = plain(f, rec[n]);
      }
      const isNew = !id;
      id = await call(model, 'save', { ids: id ? [id] : [], vals });
      dirty.clear();
      if (isNew) history.replaceState(null, '', url('form', model, { id }));
      await load();
      return true;
    })().finally(() => { saving = false; });
  }
  setGuard({ dirty: isDirty, leave: async () => { if (!isDirty()) return true; return (await guard(save)) === true; } });

  async function press(b) {
    await guard(async () => {
      if (b.confirm && !(await ask(b.confirm, 'ยืนยัน'))) return;
      document.activeElement?.blur?.();
      await chain;
      if ((isDirty() || !id) && !(await save())) return;
      const res = await call(model, b.name, { ids: [id] });
      if (!doAction(res)) await load();
    });
  }

  function fieldRow(s) {
    const { name, when } = spec(s);
    const f = fields[name];
    if (!f || !matches(when, rec)) return null;
    let el;
    const jump = h('a', { class: 'open' }, icon('open', 15));
    const aim = () => { const x = rec[name]; jump.hidden = !(f.type === 'many2one' && x && S.info.models[f.comodel]?.views.form); if (!jump.hidden) { jump.href = url('form', f.comodel, { id: x[0] }); jump.setAttribute('aria-label', 'เปิด ' + x[1]); } };
    if (editable(name)) {
      el = editor(f, rec[name], (x) => { changed(name, x); aim(); });
      refs[name] = { setValue: (x) => { el.setValue(x); aim(); } };
      aim();
    } else {
      const link = f.type === 'many2one' && rec[name] && S.info.models[f.comodel]?.views.form;
      el = h('span', { class: 'ro' }, link ? h('a', { href: url('form', f.comodel, { id: rec[name][0] }) }, rec[name][1]) : display(f, rec[name], name) || h('span', { class: 'muted' }, '–'));
      refs[name] = { setValue: (x) => { el.textContent = text(f, x) || '–'; } };
    }
    return h('div', { class: 'field' + (f.type === 'boolean' ? ' check' : '') }, h('span', { class: 'label', title: f.help || null }, f.string, f.required && editable(name) ? h('i', {}, ' *') : ''),
      h('span', { class: 'val' }, el, editable(name) && f.type === 'many2one' ? jump : null, f.help ? h('small', { class: 'muted' }, f.help) : null));
  }

  function recalc() {
    const t = v.totals?.map((x) => spec(x).name) || [];
    if (!t.includes('amount_untaxed')) return;
    const ls = Object.entries(fields).filter(([n, f]) => f.type === 'one2many' && S.info.models[f.comodel]?.fields.price_subtotal && lines[n] && ['line_ids', 'invoice_line_ids'].includes(n)).flatMap(([n]) => lines[n]).filter((l) => !l.gone);
    const a = ls.reduce((s, l) => s + (l.vals.price_subtotal || 0), 0), b = ls.reduce((s, l) => s + (l.vals.price_tax || 0), 0);
    Object.assign(rec, { amount_untaxed: a, amount_tax: b, amount_total: a + b });
    for (const n of ['amount_untaxed', 'amount_tax', 'amount_total']) refs[n]?.setValue(rec[n]);
  }

  function linesTable(t) {
    const f = fields[t.field];
    const co = S.info.models[f.comodel];
    if (!co) return h('p', { class: 'muted' }, 'คุณไม่มีสิทธิ์ดูรายการนี้');
    const cols = t.cols.map(spec).filter((c) => co.fields[c.name] && matches(c.when, rec)).map((c) => c.name);
    const can = !f.readonly && !locked() && matches(t.edit_when, rec) && co.can.w && (id ? meta.can.w : meta.can.c);
    const tb = h('tbody');
    const addRow = (l) => {
      const cells = {};
      const set = async (n, val) => {
        l.vals[n] = val; l.dirty.add(n); drawBar();
        chain = chain.then(() => guard(async () => {
          const parent = Object.fromEntries(['move_type', 'kind', 'currency_id', 'date'].filter((k) => fields[k]).map((k) => [k, rec[k]]));
          const res = await call(f.comodel, 'onchange', { vals: { ...l.vals, _parent: parent }, field: n });
          for (const [k, x] of Object.entries(res)) { l.vals[k] = x; if (!co.fields[k].readonly) l.dirty.add(k); cells[k]?.setValue(x); }
          recalc();
        }));
      };
      const tr = h('tr', {}, cols.map((n) => {
        let cf = co.fields[n];
        if (cf.domainBy) {
          const [target, source] = cf.domainBy;
          cf = Object.create(cf, { domain: { get: () => [[target, '=', plain(co.fields[source], l.vals[source]) || 0]] } });
        }
        if (can && !cf.readonly) { cells[n] = editor(cf, l.vals[n], (x) => set(n, x)); return h('td', { class: (isNum(cf) ? 'num ' : '') + 'c-' + cf.type }, cells[n]); }
        const td = h('td', { class: isNum(cf) ? 'num' : '' }, display(cf, l.vals[n], n));
        cells[n] = { setValue: (x) => td.replaceChildren(display(cf, x, n)) };
        if (!can && !co.parent && co.views.form && n === 'name') td.replaceChildren(h('a', { href: url('form', f.comodel, { id: l.id }) }, l.vals.display_name));
        return td;
      }), can && !t.fixed ? h('td', { class: 'del' }, h('button', { class: 'btn icon', 'aria-label': 'ลบบรรทัด', onclick: () => { l.gone = true; tr.remove(); drawBar(); recalc(); } }, icon('trash', 15))) : null);
      tb.append(tr);
      return tr;
    };
    lines[t.field] ??= [];
    lines[t.field].filter((l) => !l.gone).forEach(addRow);
    return h('div', {}, h('div', { class: 'scroll' }, h('table', { class: 'lines' }, h('thead', {}, h('tr', {}, cols.map((n) => h('th', { class: isNum(co.fields[n]) ? 'num' : '', title: co.fields[n].help || null }, co.fields[n].string)), can && !t.fixed ? h('th') : null)), tb)),
      can && !t.fixed ? h('button', { class: 'btn link', onclick: () => guard(async () => {
        const l = { id: null, vals: await call(f.comodel, 'default_get', {}), dirty: new Set() };
        lines[t.field].push(l); drawBar();
        addRow(l).querySelector('input,select')?.focus();
      }) }, '+ เพิ่มบรรทัด') : lines[t.field].length ? null : h('p', { class: 'muted pad' }, 'ไม่มีรายการ'));
  }

  function statusbar() {
    if (!v.status) return null;
    const f = fields[v.status];
    const box = h('div', { class: 'status', 'aria-label': f.string });
    const paint = (opts, cur, pick) => box.replaceChildren(...opts.map(([val, label]) => h(pick ? 'button' : 'span', { class: 'step' + (val === cur ? ' on' : ''), 'aria-current': val === cur ? 'step' : null, onclick: pick ? () => pick([val, label]) : null }, label)));
    if (f.type === 'selection') paint(f.options.filter(([k]) => v.status_values.includes(k) || k === rec[v.status]), rec[v.status]);
    else call(f.comodel, 'name_search', { limit: 30 }).then((opts) => {
      const again = () => paint(opts, rec[v.status]?.[0], editable(v.status) ? (x) => { changed(v.status, x); again(); if (id) guard(save); } : null);
      again();
    }).catch((e) => toast(e.message, 'bad'));
    return box;
  }

  function draw() {
    for (const k of Object.keys(refs)) delete refs[k];
    const title = id ? rec.display_name : `${meta.description}ใหม่`;
    setTitle(title);
    drawBar();
    const tname = v.title && v.title !== 'display_name' ? v.title : null;
    const heading = tname && editable(tname) ? (refs[tname] = editor(fields[tname], rec[tname], (x) => changed(tname, x))) : h('h1', {}, title);
    if (heading.tagName === 'INPUT') { heading.classList.add('title-input'); heading.placeholder = fields[tname].string; }
    const tabs = (v.tabs || []).filter((t) => matches(t.when, rec) && !(t.field === 'line_ids' && t.edit_when && !matches(t.edit_when, rec) && !lines.line_ids?.length));
    if (tab >= tabs.length) tab = 0;
    const tabBody = h('div', { class: 'tab-body' });
    const showTab = (i) => {
      tab = i;
      tabHead.querySelectorAll('button').forEach((b, j) => b.setAttribute('aria-selected', i === j));
      tabBody.replaceChildren(tabs[i].field ? linesTable(tabs[i]) : h('div', {}, tabs[i].fields.map(fieldRow)));
    };
    const tabHead = h('div', { class: 'tabs', role: 'tablist' }, tabs.map((t, i) => h('button', { role: 'tab', onclick: () => showTab(i) }, t.label)));
    const allow = (b) => !b.group || S.info.models[b.group];
    const smart = (v.smart || []).filter((s) => id && matches(s.when, rec) && (!s.groups_model || S.info.models[s.groups_model]));
    page.replaceChildren(
      h('div', { class: 'statusrow' }, h('div', { class: 'row' }, meta.can.w ? (v.buttons || []).filter((b) => matches(b.when, rec) && allow(b)).map((b) => h('button', { class: 'btn' + (b.primary ? ' primary' : ''), onclick: (e) => { const t = e.currentTarget; t.disabled = true; press(b).finally(() => { t.disabled = false; }); } }, b.label)) : null), statusbar()),
      rec._locked ? h('p', { class: 'lock muted' }, rec._locked) : '',
      h('div', { class: 'sheet' },
        smart.length ? h('div', { class: 'smart' }, smart.map((s) => h('button', { class: 'btn', onclick: () => press(s) }, h('b', {}, text(fields[s.field], rec[s.field])), ' ', s.label))) : null,
        heading,
        h('div', { class: 'cols' }, v.cols.map((c) => h('div', {}, c.map(fieldRow)))),
        tabs.length ? [tabHead, tabBody] : null,
        v.totals && matches(v.totals_when, rec) ? h('dl', { class: 'totals' }, v.totals.map(spec).filter((t) => matches(t.when, rec)).map(({ name }) => {
          const dd = h('dd', {}, fmtMoney(rec[name]));
          refs[name] = { setValue: (x) => { dd.textContent = fmtMoney(x); } };
          return [h('dt', { class: name === 'amount_total' ? 'big' : '' }, fields[name].string), Object.assign(dd, { className: name === 'amount_total' ? 'big' : '' })];
        })) : null),
      meta.log && id ? chatter() : '');
    if (tabs.length) showTab(tab);
    if (!id && heading.tagName === 'INPUT') heading.focus();
  }

  function chatter() {
    const box = h('div', { class: 'msgs' });
    const paint = (ms) => box.replaceChildren(...ms.map((m) => h('div', { class: 'msg ' + m.kind }, h('b', {}, m.author_id ? m.author_id[1] : 'ระบบ'), h('time', {}, m.date.slice(0, 16)), h('p', {}, m.body))));
    guard(async () => paint(await call(model, 'messages', { ids: [id] })));
    const inp = h('textarea', { rows: 2, placeholder: 'เขียนบันทึกถึงทีม', 'aria-label': 'ข้อความ' });
    return h('section', { class: 'chatter' }, h('h2', {}, 'ประวัติและบันทึก'), inp,
      h('button', { class: 'btn', onclick: () => guard(async () => { paint(await call(model, 'comment', { ids: [id], body: inp.value })); inp.value = ''; }) }, 'เพิ่มบันทึก'), files(), box);
  }
  // ไฟล์แนบของเอกสาร
  function files() {
    const list = h('ul', { class: 'files' });
    const size = (n) => (n < 1024 * 1024 ? `${Math.max(1, Math.round(n / 1024))} KB` : `${(n / 1024 / 1024).toFixed(1)} MB`);
    const paint = (fs) => list.replaceChildren(...fs.map((f) => h('li', {}, h('a', { href: `/file/${f.id}`, download: f.name }, f.name), h('small', { class: 'muted' }, size(f.size)),
      f.mine && meta.can.w ? h('button', { class: 'btn icon', 'aria-label': 'ลบไฟล์ ' + f.name, onclick: () => guard(async () => { if (await ask(`ลบไฟล์ “${f.name}” ถาวร?`, 'ลบ')) paint(await call(model, 'detach', { ids: [id], file: f.id })); }) }, icon('trash', 15)) : null)));
    guard(async () => paint(await call(model, 'files', { ids: [id] })));
    const pick = h('input', { type: 'file', multiple: true, hidden: true, onchange: () => guard(async () => {
      const picked = [...pick.files];
      pick.value = '';
      for (const f of picked) {
        if (f.size > 10 * 1024 * 1024) throw new Error(`“${f.name}” ใหญ่เกิน 10 MB`);
        const data = await new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result.split(',')[1] || ''); r.onerror = () => no(new Error('อ่านไฟล์ไม่ได้')); r.readAsDataURL(f); });
        paint(await call(model, 'attach', { ids: [id], name: f.name, data }));
      }
    }) });
    return h('div', { class: 'attach' }, meta.can.w ? h('button', { class: 'btn', onclick: () => pick.click() }, icon('clip', 16), 'แนบไฟล์') : null, pick, list);
  }
  await load();
}
