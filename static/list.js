import { S, call, h, icon, text, display, isNum, spec, guard, toast, ask, popup, closeMenu, url, go, fmtMoney, fmtNum, fmtMonth } from './core.js';

const LIMIT = 50;
const VIEW = { list: 'ตาราง', kanban: 'การ์ด', graph: 'กราฟ', calendar: 'ปฏิทิน' };
const memory = new Map(); // จำตัวกรองของแต่ละหน้าไว้ตอนกดย้อนกลับ

export async function listPage(root, r, crumbs) {
  const { model } = r;
  const meta = S.info.models[model];
  if (!meta) throw new Error('คุณไม่มีสิทธิ์ดูหน้านี้');
  const { fields, views } = meta;
  const kinds = r.views || ['list'];
  const st = memory.get(r.key) || { view: kinds[0], facets: [], group: null, order: views.order || null, page: 0 };
  memory.set(r.key, st);
  const cols = (r.list || views.list || ['display_name']).filter((c) => fields[c]);
  const canCreate = meta.can.c && !views.readonly && views.form;
  let picked = new Set();
  let seq = 0;

  const open = (id) => go(url('form', model, { id }));
  const domain = () => {
    const d = [...(r.domain || [])];
    for (const f of st.facets) {
      if (f.domain) d.push(...f.domain);
      else {
        // ช่องตัวเลือกค้นจากป้ายที่เห็นบนจอ
        const ss = (views.search || (fields.name ? ['name'] : cols.filter((c) => fields[c].store && ['char', 'selection', 'many2one'].includes(fields[c].type)))).filter((n) => fields[n]);
        const t = f.text.toLowerCase();
        const terms = ss.map((n) => (fields[n].type === 'selection' ? [n, 'in', fields[n].options.filter((o) => (o[1] + ' ' + o[0]).toLowerCase().includes(t)).map((o) => o[0])] : [n, 'ilike', f.text]));
        d.push(...Array(Math.max(terms.length - 1, 0)).fill('|'), ...terms);
      }
    }
    return d;
  };
  const refresh = () => { st.page = 0; picked = new Set(); draw(); };

  const search = h('input', {
    type: 'search', placeholder: 'ค้นหาแล้วกด Enter', 'aria-label': 'ค้นหา',
    onkeydown: (e) => {
      if (e.key === 'Enter' && search.value.trim()) { st.facets.push({ label: search.value.trim(), text: search.value.trim() }); search.value = ''; refresh(); }
      if (e.key === 'Backspace' && !search.value && st.facets.length) { st.facets.pop(); refresh(); }
    },
  });
  const facetBox = h('span', { class: 'facets' });
  const body = h('div', { class: 'view-body' });
  const pager = h('span', { class: 'pager' });
  const bulk = h('span', { class: 'row' });
  const groupName = (g) => fields[g.split(':')[0]].string + (g.endsWith(':month') ? ' (เดือน)' : '');

  const filterBtn = h('button', {
    class: 'btn', onclick: () => {
      const opt = (label, on, fn) => h('button', { class: 'opt' + (on ? ' on' : ''), onclick: () => { closeMenu(); fn(); refresh(); } }, label);
      popup(filterBtn, [
        views.filters?.length ? h('div', { class: 'opt-title' }, 'ตัวกรอง') : null,
        (views.filters || []).map(([label, dom]) => {
          const i = st.facets.findIndex((f) => f.label === label && f.domain);
          return opt(label, i >= 0, () => (i >= 0 ? st.facets.splice(i, 1) : st.facets.push({ label, domain: dom })));
        }),
        h('div', { class: 'opt-title' }, 'จัดกลุ่มตาม'),
        (views.groupby || []).map((g) => opt(groupName(g), st.group === g, () => { st.group = st.group === g ? null : g; })),
        views.groupby?.length ? null : h('div', { class: 'opt muted' }, 'ไม่มีตัวเลือก'),
      ]);
    },
  }, 'ตัวกรอง / จัดกลุ่ม');
  const switcher = h('span', { class: 'switch' }, kinds.length > 1 ? kinds.map((k) => h('button', {
    class: 'btn icon', title: VIEW[k], 'data-k': k,
    'aria-label': VIEW[k], onclick: () => { st.view = k; refresh(); },
  }, icon(k))) : null);

  root.append(h('div', { class: 'control' },
    h('div', { class: 'row grow' }, canCreate ? h('button', { class: 'btn primary', onclick: () => go(url('form', model, { defaults: r.defaults })) }, 'สร้างใหม่') : null, crumbs, bulk),
    h('div', { class: 'searchbox' }, facetBox, search), filterBtn, pager, switcher), body);

  async function draw() {
    const me = ++seq;
    facetBox.replaceChildren(...st.facets.map((f, i) => h('span', { class: 'facet' }, f.label, h('button', { 'aria-label': 'เอาตัวกรองออก', onclick: () => { st.facets.splice(i, 1); refresh(); } }, '×'))),
      ...(st.group && st.view === 'list' ? [h('span', { class: 'facet group' }, groupName(st.group), h('button', { 'aria-label': 'เลิกจัดกลุ่ม', onclick: () => { st.group = null; refresh(); } }, '×'))] : []));
    switcher.querySelectorAll('button').forEach((b) => b.classList.toggle('on', b.dataset.k === st.view));
    pager.replaceChildren();
    drawBulk();
    const out = await guard({ list: st.group ? grouped : table, kanban, graph, calendar }[st.view]);
    if (out && me === seq) body.replaceChildren(out);
  }

  function drawBulk() {
    bulk.replaceChildren(...(picked.size ? [h('span', { class: 'muted' }, `เลือก ${picked.size} รายการ`),
      meta.can.d && !views.readonly ? h('button', {
        class: 'btn', onclick: () => guard(async () => {
          if (!(await ask(`ลบ ${picked.size} รายการถาวร? กู้คืนไม่ได้`, 'ลบ'))) return;
          await call(model, 'unlink', { ids: [...picked] });
          toast('ลบแล้ว'); refresh();
        }),
      }, 'ลบ') : null].filter(Boolean) : []),
    st.view === 'list' ? h('button', { class: 'btn', onclick: () => guard(exportCsv) }, 'ส่งออก CSV') : '');
  }

  async function exportCsv() {
    const dom = picked.size ? [['id', 'in', [...picked]], ...domain()] : domain();
    const { records, total } = await call(model, 'search_read', { domain: dom, fields: cols, order: st.order, limit: 10000 });
    const cell = (c, v) => {
      let s = isNum(fields[c]) ? String(v ?? '') : fields[c].type === 'date' ? v || '' : text(fields[c], v);
      if (!isNum(fields[c]) && /^[=+\-@\t]/.test(s)) s = "'" + s; // กันสูตรแฝงเมื่อเปิดใน Excel
      return '"' + s.replaceAll('"', '""') + '"';
    };
    const csv = '\ufeff' + [cols.map((c) => `"${fields[c].string}"`), ...records.map((x) => cols.map((c) => cell(c, x[c])))].map((x) => x.join(',')).join('\r\n');
    const a = h('a', { href: URL.createObjectURL(new Blob([csv], { type: 'text/csv' })), download: model + '.csv' });
    a.click();
    URL.revokeObjectURL(a.href);
    toast(`ส่งออก ${records.length} รายการ` + (total > records.length ? ` จาก ${total} (จำกัด 10,000)` : ''));
  }

  const row = (x) => h('tr', { tabindex: 0, class: views.form ? 'click' : '', onclick: () => views.form && open(x.id), onkeydown: (e) => { if (e.key === 'Enter' && e.target.tagName === 'TR' && views.form) open(x.id); } },
    h('td', { class: 'chk', onclick: (e) => e.stopPropagation() }, h('input', { type: 'checkbox', 'aria-label': 'เลือก ' + x.display_name, checked: picked.has(x.id), onchange: (e) => { e.target.checked ? picked.add(x.id) : picked.delete(x.id); drawBulk(); } })),
    cols.map((c) => h('td', { class: isNum(fields[c]) ? 'num' : '' }, display(fields[c], x[c], c))));
  const head = () => h('thead', {}, h('tr', {}, h('th', { class: 'chk' }), cols.map((c) => {
    const f = fields[c];
    const cur = st.order === c ? 1 : st.order === c + ' desc' ? -1 : 0;
    return h('th', { class: isNum(f) ? 'num' : '', 'aria-sort': cur ? (cur > 0 ? 'ascending' : 'descending') : null },
      f.store ? h('button', { class: 'sort', onclick: () => { st.order = cur > 0 ? c + ' desc' : c; draw(); } }, f.string, cur ? (cur > 0 ? ' ↑' : ' ↓') : '') : f.string);
  })));
  const empty = () => h('div', { class: 'empty' }, h('b', {}, st.facets.length ? 'ไม่พบรายการที่ตรงกับตัวกรอง' : 'ยังไม่มีข้อมูล'), canCreate && !st.facets.length ? h('p', {}, 'กด “สร้างใหม่” เพื่อเริ่มรายการแรก') : null);

  function drawPager(total) {
    const a = st.page * LIMIT;
    pager.replaceChildren(h('span', {}, total ? `${a + 1}–${Math.min(a + LIMIT, total)} / ${total}` : '0'),
      h('button', { class: 'btn icon', 'aria-label': 'หน้าก่อน', disabled: !st.page, onclick: () => { st.page--; draw(); } }, '‹'),
      h('button', { class: 'btn icon', 'aria-label': 'หน้าถัดไป', disabled: a + LIMIT >= total, onclick: () => { st.page++; draw(); } }, '›'));
  }

  async function table() {
    const { records, total } = await call(model, 'search_read', { domain: domain(), fields: fields.currency_rate ? [...cols, 'currency_rate'] : cols, order: st.order, limit: LIMIT, offset: st.page * LIMIT });
    drawPager(total);
    if (!total) return empty();
    const sums = cols.filter((c) => fields[c].type === 'money' && !/price|cost/.test(c));
    const foreign = records.some((x) => (x.currency_rate ?? 1) !== 1);     // มีสกุลเงินอื่นปน: รวมเป็นบาท
    const baht = (x, c) => x[c] * (foreign && c !== 'amount_base' ? x.currency_rate : 1);
    return h('div', { class: 'scroll' }, h('table', { class: 'list' }, head(), h('tbody', {}, records.map(row)),
      sums.length ? h('tfoot', {}, h('tr', {}, h('td', {}), cols.map((c, i) => h('td', { class: isNum(fields[c]) ? 'num' : '' }, i === 0 ? (foreign ? 'รวมหน้านี้ (บาท)' : 'รวมหน้านี้') : sums.includes(c) ? fmtMoney(records.reduce((s, x) => s + baht(x, c), 0)) : '')))) : null));
  }

  const measures = () => cols.filter((c) => fields[c].type === 'money' && fields[c].store && !/price/.test(c));
  async function grouped() {
    const sums = measures();
    const groups = await call(model, 'read_group', { domain: domain(), groupby: st.group, sums });
    if (!groups.length) return empty();
    return h('div', { class: 'scroll' }, h('table', { class: 'list' }, head(), groups.map((g) => {
      const tb = h('tbody');
      let shown = false, turn = 0;
      const btn = h('button', { class: 'sort', 'aria-expanded': 'false' }, `▸ ${fmtMonth(g.label)} (${g.count})`);
      const first = Math.max(1, cols.findIndex((c) => sums.includes(c)));
      const headRow = h('tr', { class: 'group click', onclick: () => guard(async () => {
        const me = ++turn;
        shown = !shown;
        btn.textContent = `${shown ? '▾' : '▸'} ${fmtMonth(g.label)} (${g.count})`;
        btn.setAttribute('aria-expanded', shown);
        while (headRow.nextSibling) headRow.nextSibling.remove();
        if (shown) {
          const { records } = await call(model, 'search_read', { domain: [...domain(), ...g.domain], fields: cols, order: st.order, limit: 200 });
          if (me === turn) tb.append(...records.map(row), g.count > 200 ? h('tr', {}, h('td', { colspan: cols.length + 1, class: 'muted' }, 'แสดง 200 รายการแรก')) : '');
        }
      }) }, h('td', { colspan: first + 1 }, btn), cols.slice(first).map((c) => h('td', { class: 'num' }, sums.includes(c) ? fmtMoney(g.sums[c]) : '')));
      tb.append(headRow);
      return tb;
    })));
  }

  // ---- kanban
  const card = (k) => (x) => h('a', { class: 'card' + (x.priority > 0 ? ' hot' : ''), href: url('form', model, { id: x.id }), draggable: k.drag && meta.can.w ? 'true' : 'false', ondragstart: (e) => { e.dataTransfer.setData('text/plain', x.id); e.dataTransfer.effectAllowed = 'move'; } },
    h('b', {}, x[k.title] || x.display_name),
    k.fields.map((n) => { const t = text(fields[n], x[n]); return t ? h('span', { class: fields[n].type === 'money' ? 'strong' : 'sub' }, isNum(fields[n]) ? `${fields[n].string} ${t}` : t) : null; }));

  async function kanban() {
    const k = views.kanban;
    const want = [k.title, ...k.fields, ...(k.group ? [k.group] : []), ...(fields.priority ? ['priority'] : [])];
    if (!k.group) {
      const { records, total } = await call(model, 'search_read', { domain: domain(), fields: want, limit: LIMIT, offset: st.page * LIMIT });
      drawPager(total);
      return total ? h('div', { class: 'cards' }, records.map(card(k))) : empty();
    }
    const gf = fields[k.group];
    const [groups, all] = await Promise.all([call(model, 'read_group', { domain: domain(), groupby: k.group, sums: views.measure ? [views.measure] : [] }),
      gf.type === 'many2one' ? call(gf.comodel, 'name_search', { limit: 50 }) : gf.options]);
    const base = domain();
    const colsData = await Promise.all(all.map(async ([value, label]) => {
      const g = groups.find((x) => x.value === value);
      const recs = g ? (await call(model, 'search_read', { domain: [...base, ...g.domain], fields: want, limit: 60 })).records : [];
      return { value, label, g, recs };
    }));
    return h('div', { class: 'board' }, colsData.map(({ value, label, g, recs }) => {
      const col = h('section', { class: 'col', 'aria-label': label },
        h('header', {}, h('b', {}, label), h('span', { class: 'muted' }, g ? g.count : 0),
          k.drag && canCreate ? h('button', { class: 'btn icon', 'aria-label': 'เพิ่มใน ' + label, onclick: () => go(url('form', model, { defaults: { ...r.defaults, [k.group]: value } })) }, '+') : null),
        views.measure ? h('div', { class: 'sum' }, g ? (fields[views.measure].type === 'money' ? fmtMoney : fmtNum)(g.sums[views.measure]) : '–') : null,
        recs.map(card(k)), g && g.count > recs.length ? h('div', { class: 'muted' }, `และอีก ${g.count - recs.length} รายการ`) : null);
      if (k.drag && meta.can.w) {
        col.addEventListener('dragover', (e) => { e.preventDefault(); e.dataTransfer.dropEffect = 'move'; col.classList.add('over'); });
        col.addEventListener('dragleave', () => col.classList.remove('over'));
        col.addEventListener('drop', (e) => {
          e.preventDefault(); col.classList.remove('over');
          const id = Number(e.dataTransfer.getData('text/plain'));
          if (id && !recs.some((x) => x.id === id)) guard(async () => { await call(model, 'save', { ids: [id], vals: { [k.group]: value } }); draw(); });
        });
      }
      return col;
    }));
  }

  // ---- ปฏิทินรายเดือน เริ่มวันจันทร์
  async function calendar() {
    const c = views.calendar;
    const last = c.stop || c.start;
    const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
    st.month ??= S.info.today.slice(0, 7);
    const first = new Date(st.month + '-01T00:00');
    const move = (n) => { const d = new Date(first); d.setMonth(d.getMonth() + n); st.month = iso(d).slice(0, 7); draw(); };
    const day = new Date(first);
    day.setDate(1 - ((first.getDay() + 6) % 7));
    const days = [];
    do { for (let i = 0; i < 7; i++) { days.push(iso(day)); day.setDate(day.getDate() + 1); } } while (iso(day).slice(0, 7) === st.month);
    const { records, total } = await call(model, 'search_read', { domain: [...domain(), [c.start, '<=', days.at(-1)], [last, '>=', days[0]]], fields: [c.start, last, ...(c.time ? [c.time] : [])], order: c.time || c.start, limit: 1000 });
    const cell = (d) => {
      const all = records.filter((x) => x[c.start] <= d && x[last] >= d);
      const shown = st.day === d ? all : all.slice(0, 4);
      return h('div', { class: 'cal-day' + (d.slice(0, 7) === st.month ? '' : ' out') + (d === S.info.today ? ' today' : ''), 'data-d': d },
        h('div', { class: 'cal-num' }, h('span', {}, Number(d.slice(8))), canCreate && (c.ends || !fields[c.start].readonly) ? h('button', { class: 'btn icon', 'aria-label': `เพิ่มวันที่ ${d}`, onclick: () => go(url('form', model, { defaults: { ...r.defaults, ...(c.ends ? { [c.time]: d + ' 09:00:00', [c.ends]: d + ' 10:00:00' } : { [c.start]: d, ...(c.stop ? { [c.stop]: d } : {}) }) } })) }, '+') : null),
        shown.map((x) => h('a', { class: 'cal-item', href: url('form', model, { id: x.id }), title: x.display_name }, c.time && x[c.start] === d ? h('b', {}, x[c.time].slice(11, 16) + ' ') : null, x.display_name)),
        all.length > shown.length ? h('button', { class: 'btn link', onclick: () => { st.day = d; draw(); } }, `อีก ${all.length - shown.length} รายการ`) : null);
    };
    return h('div', { class: 'panel cal' }, h('div', { class: 'row' }, h('button', { class: 'btn icon', 'aria-label': 'เดือนก่อน', onclick: () => move(-1) }, '‹'),
      h('b', { class: 'cal-title' }, fmtMonth(st.month)), h('button', { class: 'btn icon', 'aria-label': 'เดือนถัดไป', onclick: () => move(1) }, '›'),
      h('button', { class: 'btn', onclick: () => { st.month = S.info.today.slice(0, 7); draw(); } }, 'วันนี้'), total > records.length ? h('span', { class: 'muted' }, `แสดง ${records.length} จาก ${total} รายการ`) : null),
      h('div', { class: 'cal-grid' }, ['จ', 'อ', 'พ', 'พฤ', 'ศ', 'ส', 'อา'].map((d) => h('div', { class: 'cal-head' }, d)), days.map(cell)));
  }

  // ---- graph: แท่งแนวนอนสีเดียว มีตัวเลขกำกับทุกแท่ง
  async function graph() {
    const by = st.graphBy || views.groupby[0];
    const m = views.measure;
    const groups = await call(model, 'read_group', { domain: domain(), groupby: by, sums: m ? [m] : [] });
    const val = (g) => (m ? g.sums[m] : g.count);
    if (!by.endsWith(':month')) groups.sort((a, b) => val(b) - val(a));
    const max = Math.max(...groups.map(val), 1);
    return h('div', { class: 'panel' },
      h('div', { class: 'row' }, h('label', {}, 'จัดกลุ่มตาม ', h('select', { onchange: (e) => { st.graphBy = e.target.value; draw(); } }, views.groupby.map((g) => h('option', { value: g, selected: g === by }, groupName(g))))),
        h('span', { class: 'muted' }, m ? fields[m].string : 'จำนวนรายการ')),
      groups.length ? bars(groups.map((g) => [fmtMonth(g.label), val(g)]), max, !m || fields[m].type !== 'money') : empty());
  }
  await draw();
}

export function bars(rows, max = Math.max(...rows.map((r) => r[1]), 1), plain = false) {
  return h('div', { class: 'bars', role: 'table' }, rows.map(([label, v]) => h('div', { class: 'bar-row', role: 'row' },
    h('span', { class: 'bar-label', role: 'cell' }, label), h('span', { class: 'bar-track', 'aria-hidden': 'true' }, h('span', { class: 'bar', style: `width:${Math.max(0, (v / max) * 100)}%` })),
    h('span', { class: 'num', role: 'cell' }, (plain ? fmtNum : fmtMoney)(v)))));
}
