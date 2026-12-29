/**
 * The page of a dashboard in its same-origin frame: what it displays, what its reader changed there, and putting that
 * back in another version of it. Knows nothing of the conversation nor of the panel.
 */

// What is known of the page a frame holds now, one record per page: see followPages
const dashboardRecords = new WeakMap();

const DASHBOARD_TIMEOUT = 20000;

// =============================================================================
// What the page displays
// =============================================================================

function controlText(control) {
  if (control.type === 'checkbox') return control.checked ? 'coché' : 'non coché';
  if (control.type === 'radio') return control.checked ? labelText(control) : '';
  if (control.tagName === 'SELECT') return [...control.selectedOptions].map((o) => o.textContent.trim()).join(', ');
  return control.value;
}

function labelText(control) {
  const named = control.getAttribute('aria-labelledby');
  const label = named ? control.ownerDocument.getElementById(named.split(' ')[0]) : control.labels?.[0];
  if (control.getAttribute('aria-label') || !label) return control.getAttribute('aria-label') ?? '';
  // Why: a label around its field holds the field's own text too, every option of a list included.
  const words = label.cloneNode(true);
  for (const field of words.querySelectorAll('select, textarea, script, style')) field.remove();
  return words.textContent.replace(/\s+/g, ' ').trim();
}

function controlName(control) {
  if (control.type !== 'radio') return labelText(control);
  return control.closest('fieldset')?.querySelector('legend')?.textContent.trim() || control.name;
}

// Why: most dashboards do not label their filters; their name in the code still says what they are.
function controlSaid(control) {
  return controlName(control) || control.placeholder || control.title || control.name || control.id;
}

function isDisplayed(element) {
  return element.getClientRects().length > 0;
}

// Why: of two fields or buttons that nothing tells apart, the wrong one could be changed.
function dropSharedKeys(found) {
  const seen = new Set();
  const twice = new Set(found.map(({ key }) => key).filter((key) => seen.has(key) || !seen.add(key)));
  for (const item of found) if (twice.has(item.key)) item.key = null;
  return found;
}

function dashboardControls(page) {
  const unread = ['hidden', 'password', 'file', 'button', 'submit', 'reset', 'image'];
  const controls = [...page.querySelectorAll('input, select, textarea')]
    .filter((control) => !unread.includes(control.type))
    .map((control) => {
      const choice = ['checkbox', 'radio'].includes(control.type) ? `=${control.value}` : '';
      const named = control.name || labelText(control);
      // Why: a field that nothing names could only be found again by its rank, which a new version may shift.
      return { control, key: control.id || (named ? named + choice : null) };
    });
  return dropSharedKeys(controls);
}

const DASHBOARD_TABS = '[role="tab"], .tab, .tab-btn, .nav-link, [data-tab]';

function dashboardTabs(page) {
  return [...page.querySelectorAll(DASHBOARD_TABS)].filter(isDisplayed).map((tab) => ({
    tab,
    name: tab.textContent.replace(/\s+/g, ' ').trim().slice(0, 80),
    active: tab.getAttribute('aria-selected') === 'true' || tab.classList.contains('active'),
  }));
}

function isSelected(button) {
  return (
    ['aria-pressed', 'aria-selected', 'aria-checked'].some((name) => button.getAttribute(name) === 'true') ||
    ['active', 'selected', 'is-active', 'is-selected', 'on'].some((name) => button.classList.contains(name))
  );
}

function shortText(element) {
  return element?.textContent.replace(/\s+/g, ' ').trim().slice(0, 80) ?? '';
}

/**
 * What a group of buttons chooses: its own name, else the few words just before its buttons
 */
function choiceLabel(group, first) {
  const named = group.getAttribute('aria-labelledby')?.split(' ')[0];
  const own = group.getAttribute('aria-label') || shortText(named && group.ownerDocument.getElementById(named));
  if (own) return own;
  const before = first.previousElementSibling ?? group.previousElementSibling;
  const legend = group.closest('fieldset')?.querySelector('legend');
  const words = before && !before.querySelector('button, input, select, textarea') ? before.textContent.trim() : '';
  return shortText(legend) || (words.length <= 60 ? words.replace(/\s+/g, ' ') : '');
}

/**
 * The filters made of buttons: each group of sibling buttons, alone in their items or not, and which are selected
 */
function dashboardChoices(page) {
  const groups = new Map();
  for (const button of page.querySelectorAll('button, [role="button"], [role="radio"], [role="checkbox"]')) {
    if (button.matches(`${DASHBOARD_TABS}, input`)) continue;
    const parent = button.parentElement;
    const group = parent.children.length === 1 && parent.parentElement ? parent.parentElement : parent;
    groups.set(group, [...(groups.get(group) ?? []), button]);
  }
  const choices = [...groups]
    .filter(([, buttons]) => buttons.length > 1)
    .map(([group, buttons]) => {
      const first = buttons[0].parentElement === group ? buttons[0] : buttons[0].parentElement;
      const label = choiceLabel(group, first);
      // Why: a text may hold a count that a new version changes; the data of a button says better which one it is.
      const data = buttons.map((button) =>
        Object.entries(button.dataset)
          .filter(([, value]) => !['true', 'false'].includes(value))
          .join('&'),
      );
      return {
        label: isDisplayed(group) ? label || 'Choix' : '',
        buttons: buttons.map((button, i) => {
          const name = button.getAttribute('aria-label') || shortText(button) || button.title;
          const known = data[i] && data.indexOf(data[i]) === data.lastIndexOf(data[i]);
          const key = button.id || `${group.id || label}/${known ? data[i] : `${data[i]}/${name}`}`;
          return { button, key, name, selected: isSelected(button) };
        }),
      };
    });
  dropSharedKeys(choices.flatMap(({ buttons }) => buttons));
  return choices;
}

/**
 * What a button says of itself, without accents
 */
function wordsOf(button) {
  const said = ['id', 'class', 'title', 'aria-label', 'data-action', 'onclick'].map((name) =>
    button.getAttribute(name),
  );
  const words = [button.textContent, ...said].join(' ').normalize('NFD').replace(/\p{M}/gu, '');
  return words.replace(/([a-z])([A-Z])/g, '$1 $2');
}

/**
 * Whether a button says that it does more than change what the page displays
 */
function doesMore(button) {
  const does =
    /(?<!\p{L})(enregistrer|sauvegarder|sauver|envoyer|exporter|export|telecharger|supprimer|valider|publier|partager|imprimer|copier|save|send|submit|delete|remove|download|publish|share|print|copy)(?!\p{L})/iu;
  return (
    Boolean(button.form && button.type === 'submit') ||
    Boolean(button.closest('a[href]:not([href^="#"])')) ||
    does.test(wordsOf(button)) ||
    /location|href|fetch|open\(/.test(button.getAttribute('onclick') ?? '')
  );
}

/**
 * Whether clicking a button only makes a choice, as far as it says: when unsure, it does not. Why: a button that
 * resets its group chooses nothing, yet the choices beside it can still be put back.
 */
function onlyChooses(button) {
  const resets = /(?<!\p{L})(reinitialiser|reset|vider|effacer|clear)(?!\p{L})/iu;
  return !button.disabled && !doesMore(button) && !resets.test(wordsOf(button));
}

/**
 * What a dashboard's page shows now: its address, the values of its fields, its buttons and tabs, where it is scrolled
 */
function readDashboard(frame) {
  const view = frame.contentWindow;
  return {
    path: view.location.pathname,
    search: view.location.search,
    hash: view.location.hash,
    controls: dashboardControls(frame.contentDocument).map(({ control, key }) => ({
      key,
      chosen: ['checkbox', 'radio'].includes(control.type)
        ? control.checked
        : control.multiple && control.options
          ? [...control.selectedOptions].map((option) => option.value)
          : control.value,
      label: isDisplayed(control) ? controlSaid(control).slice(0, 200) : '',
      text: controlText(control).slice(0, 300),
      box: control.type === 'checkbox' ? shortText(control.closest('fieldset')?.querySelector('legend')) : null,
      written: control.tagName === 'TEXTAREA',
    })),
    choices: dashboardChoices(frame.contentDocument).map(({ label, buttons }) => ({
      label,
      buttons: buttons.map(({ button, key, name, selected }) => ({ key, name, selected, more: doesMore(button) })),
    })),
    tabs: dashboardTabs(frame.contentDocument)
      .filter((tab) => tab.active)
      .map((tab) => tab.name),
    scroll: [view.scrollX, view.scrollY],
  };
}

/**
 * What a page displays, for whoever cannot see it: [name, value] pairs, what its reader changed first. A list of boxes
 * makes one pair, and what is written in a comment is left out: it is not a filter, and may be about someone.
 */
function describeDashboard({ controls, choices, set = [] }) {
  const boxes = new Map();
  for (const control of controls) {
    if (control.label && control.box !== null) boxes.set(control.box, [...(boxes.get(control.box) ?? []), control]);
  }
  const lists = [...boxes].filter(([, listed]) => listed.length > 3);
  const listed = new Set(lists.flatMap(([, found]) => found));
  const changed = new Set(set.map(({ key }) => key));
  const single = controls.filter((control) => !listed.has(control) && !control.written);
  return [
    ...single.filter(({ key }) => key && changed.has(key)),
    ...choices.map(({ label, buttons }) => ({
      label,
      text: buttons
        .filter(({ selected }) => selected)
        .map(({ name }) => name)
        .join(', '),
    })),
    ...lists.map(([box, found]) => {
      const ticked = found.filter(({ chosen }) => chosen).map(({ label }) => label);
      return { label: box || 'Cases cochées', text: `${ticked.length} sur ${found.length} : ${ticked.join(', ')}` };
    }),
    ...single.filter(({ key }) => !key || !changed.has(key)),
  ]
    .filter(({ label, text }) => label && text)
    .map(({ label, text }) => [label, text]);
}

/**
 * What a page showed before its reader touched it: what it shows once still, save for what they touched earlier
 */
function startOfDashboard(frame) {
  const record = dashboardRecords.get(frame);
  if (record.start) return record.start;
  const now = readDashboard(frame);
  const buttons = ({ choices }) =>
    choices.flatMap((choice) => choice.buttons).map(({ key, selected }) => [key, selected]);
  const early = buttons(record.before ?? now).filter(([key]) => record.touched.has(key));
  return {
    controls: new Map(
      now.controls.map(({ key, chosen }) => [key, record.touched.has(key) ? null : JSON.stringify(chosen)]),
    ),
    buttons: new Map([...buttons(now), ...early]),
    tabs: (record.turned ? record.before : now).tabs,
  };
}

/**
 * What its reader changed in a page since it was loaded, and only that. Why: a value they never touched belongs to
 * the page; put back, it would hide a new default, or write an old value over what someone else saved since.
 */
function changedInDashboard({ frame }) {
  const state = readDashboard(frame);
  const start = startOfDashboard(frame);
  const { unsaved } = dashboardRecords.get(frame);
  // Why: a text that may have been saved, laid back, could be saved again over what someone else wrote since.
  const drafts = new Set(draftsOf(frame).filter((field) => !unsaved.get(field).doubtful));
  const written = new Set(
    dashboardControls(frame.contentDocument)
      .filter(({ control }) => drafts.has(control))
      .map(({ key }) => key),
  );
  const { beyond, changed: played, wrote } = dashboardRecords.get(frame);
  const chosen = state.choices.filter(({ buttons }) => buttons.some(({ selected }) => selected));
  const changed = state.choices.filter(({ buttons }) =>
    buttons.some(({ key, selected }) => key && start.buttons.has(key) && start.buttons.get(key) !== selected),
  );
  // Why: with one button of a group set aside, bringing the others back could click one its reader never chose.
  const wholly = ({ buttons }) =>
    buttons.every(({ key, selected, more }) => !more && (key ? !beyond.has(key) : !selected));
  return {
    ...state,
    choices: chosen,
    set: state.controls
      .filter(
        ({ key, chosen }) =>
          played.has(key) && start.controls.has(key) && start.controls.get(key) !== JSON.stringify(chosen),
      )
      .map((control) => ({ ...control, draft: written.has(control.key) })),
    wrote,
    pressed: changed.filter(wholly).map(({ buttons }) => buttons.filter(({ key }) => key)),
    turned: state.tabs.filter((tab) => !start.tabs.includes(tab)),
  };
}

// Why: a page that saved what is set in it reads it back itself; playing it again could write it over what someone else
// saved since. A text it never sent is only laid back in its field, which writes nothing.
function toPutBack(state) {
  return state.wrote ? { ...state, set: state.set.filter(({ draft }) => draft), pressed: [] } : state;
}

/**
 * The field its reader is writing in, if any; a list or a box to tick is set at once
 */
function fieldBeingUsed(frame) {
  const focused = document.activeElement === frame ? frame.contentDocument.activeElement : null;
  const set = ['button', 'submit', 'reset', 'image', 'checkbox', 'radio'].map((type) => `[type="${type}"]`);
  const isField = `input:not(${set}), textarea`;
  return focused?.isContentEditable || focused?.matches(isField) ? focused : null;
}

/**
 * Click the buttons of a group until they are selected as they were, each once at most: `clicked` holds those that were
 */
async function pressButtons(frame, wanted, clicked) {
  const found = () => dashboardChoices(frame.contentDocument).flatMap(({ buttons }) => buttons);
  for (;;) {
    const now = new Map(found().map((button) => [button.key, button]));
    if (wanted.some(({ key }) => now.has(key) && doesMore(now.get(key).button))) return;
    const differing = wanted.filter(({ key, selected }) => now.has(key) && now.get(key).selected !== selected);
    const free = differing.filter(({ key }) => !clicked.has(key) && onlyChooses(now.get(key).button));
    // Why: unselecting comes last, and only when nothing is missing: a group may need one of its buttons selected.
    const missing = wanted.some(({ key, selected }) => selected && !now.get(key)?.selected);
    const next = free.find(({ selected }) => selected) ?? (missing ? undefined : free[0]);
    if (!next) return;
    clicked.add(next.key);
    now.get(next.key).button.click();
    if (found().find(({ key }) => key === next.key)?.selected !== next.selected) await stillDashboard(frame);
  }
}

/**
 * Whether a field holds a value it had
 */
function holds(control, chosen) {
  if (typeof chosen === 'boolean') return control.checked === chosen;
  if (!Array.isArray(chosen)) return control.value === chosen;
  const selected = [...(control.selectedOptions ?? [])].map((option) => option.value);
  return selected.length === chosen.length && selected.every((value) => chosen.includes(value));
}

/**
 * Give a field a value it had. Returns whether it changed: not when the page no longer offers that value.
 */
function putBack(control, chosen) {
  const options = [...(control.options ?? [])];
  if (typeof chosen === 'boolean') {
    if (control.checked === chosen) return false;
    control.checked = chosen;
  } else if (Array.isArray(chosen)) {
    if (options.every((option) => option.selected === chosen.includes(option.value))) return false;
    for (const option of options) option.selected = chosen.includes(option.value);
  } else {
    if (control.value === chosen) return false;
    if (control.options && !options.some((option) => option.value === chosen)) return false;
    control.value = chosen;
  }
  return true;
}

/**
 * What a page still lacks of what its reader had changed: tabs, buttons and fields, each by its name
 */
function notPutBack(frame, { turned, pressed, set }) {
  const page = frame.contentDocument;
  const active = new Set(dashboardTabs(page).flatMap((tab) => (tab.active ? [tab.name] : [])));
  const buttons = new Map(dashboardChoices(page).flatMap((choice) => choice.buttons.map((b) => [b.key, b.selected])));
  const controls = new Map(dashboardControls(page).map(({ control, key }) => [key, control]));
  return [
    ...turned.filter((name) => !active.has(name)),
    ...pressed.flatMap((group) => {
      const differing = group.filter(({ key, selected }) => (buttons.get(key) ?? false) !== selected);
      const wanted = differing.filter(({ selected }) => selected);
      return (wanted.length ? wanted : differing).map(({ name }) => name);
    }),
    ...set
      .filter(({ key, chosen }) => !controls.has(key) || !holds(controls.get(key), chosen))
      .map(({ key, label }) => label || key),
  ];
}

/**
 * Put back in a page what its reader had changed: tabs and buttons first, which may show other fields, then the
 * fields. Resolves to what it still lacks. Why: a filter may offer its choices only once another is set and a request
 * answered, so the page is read again, once still, as long as that brings something back.
 */
async function restoreDashboard(frame, state) {
  const record = dashboardRecords.get(frame);
  record.wrote ||= state.wrote;
  const clicked = new Set();
  let lacks = notPutBack(frame, state);
  for (let round = 0; lacks.length && round < 10; round++) {
    await putBackOnce(frame, state, clicked);
    await stillDashboard(frame);
    const before = String(lacks);
    lacks = notPutBack(frame, state);
    if (String(lacks) === before) break;
  }
  return lacks;
}

async function putBackOnce(frame, state, clicked) {
  const record = dashboardRecords.get(frame);
  for (const { tab, name, active } of dashboardTabs(frame.contentDocument)) {
    const leaves = tab.tagName === 'A' && !(tab.getAttribute('href') ?? '#').startsWith('#');
    if (!active && !leaves && state.turned.includes(name)) tab.click();
  }
  for (const wanted of state.pressed) await pressButtons(frame, wanted, clicked);
  const read = () => new Map(dashboardControls(frame.contentDocument).map(({ control, key }) => [key, control]));
  let controls = read();
  for (const { key, chosen, draft } of state.set) {
    // Why: a page may build its fields again each time one changes.
    if (controls.get(key)?.isConnected === false) controls = read();
    const control = controls.get(key);
    if (!control || !putBack(control, chosen)) continue;
    if (draft) {
      record.changed.add(key);
      record.unsaved.set(control, {});
    }
    if (state.wrote) continue;
    control.dispatchEvent(new Event('input', { bubbles: true }));
    control.dispatchEvent(new Event('change', { bubbles: true }));
  }
}

/**
 * Whether a page lacks a text of its reader that was to be put back in it; in one that is not known to save, only a
 * comment counts
 */
function dropsDraft(frame, { set }, persists) {
  const held = new Map(dashboardControls(frame.contentDocument).map(({ control, key }) => [key, control.value]));
  return set.some(({ key, chosen, draft, written }) => draft && (persists || written) && held.get(key) !== chosen);
}

function scrollDashboard(frame, [left, top]) {
  frame.contentWindow.scrollTo({ left, top, behavior: 'instant' });
}

// =============================================================================
// Loading a page
// =============================================================================

/**
 * Whether a request may write something; a query that only reads goes by POST too
 */
function mayWrite(address, options) {
  const method = (options?.method ?? address?.method ?? 'GET').toUpperCase();
  if (['GET', 'HEAD'].includes(method)) return false;
  const body = String(options?.body ?? '');
  if (!String(address?.url ?? address).endsWith('/api/query') || !body) return true;
  let sql;
  try {
    sql = JSON.parse(body)?.sql;
  } catch {
    return /"sql"/.test(body);
  }
  if (!sql) return false;
  const query = String(sql).replace(/^(\s|\(|--.*|\/\*[\s\S]*?\*\/)+/, '');
  return !/^(select|with)\b/i.test(query) || /\b(insert|update|delete|merge)\b/i.test(query);
}

/**
 * Note what goes wrong in a page, what it still waits for and what its reader does, from before its first script
 */
function watchPage(frame, record) {
  const view = frame.contentWindow;
  view.performance.setResourceTimingBufferSize(5000);
  view.addEventListener(
    'error',
    (e) => {
      if (e.message?.startsWith('ResizeObserver loop')) return;
      record.errors.push(e.message || `file ${(e.target.src || e.target.href || '').split('?')[0]}`);
    },
    true,
  );
  view.addEventListener('unhandledrejection', (e) => record.errors.push(String(e.reason)));
  const goesBeyond = () => {
    if (record.clicked) record.beyond.add(record.clicked);
  };
  const pageFetch = view.fetch;
  view.fetch = (...args) => {
    const writes = mayWrite(...args);
    const carried = writes && noteWrite(record);
    const answer = pageFetch.apply(view, args);
    record.waiting++;
    answer.then(
      (response) => {
        record.waiting--;
        if (writes) noteAnswer(record, carried, response.ok, args[1]?.body);
      },
      () => {
        record.waiting--;
        if (writes) noteAnswer(record, carried, false, args[1]?.body);
      },
    );
    return answer;
  };
  const { open: pageOpen, send: pageSend } = view.XMLHttpRequest.prototype;
  const asked = new WeakMap();
  view.XMLHttpRequest.prototype.open = function (method, ...rest) {
    asked.set(this, { address: rest[0], method });
    return pageOpen.call(this, method, ...rest);
  };
  view.XMLHttpRequest.prototype.send = function (body) {
    const { address, method } = asked.get(this) ?? {};
    if (mayWrite(address, { method, body })) {
      const carried = noteWrite(record);
      this.addEventListener('loadend', () => noteAnswer(record, carried, this.status > 0 && this.status < 400, body));
    }
    record.waiting++;
    this.addEventListener('loadend', () => record.waiting--, { once: true });
    return pageSend.call(this, body);
  };
  // Why: a tab opened, a beacon sent or a file made are not changes of the page.
  for (const [owner, name] of [
    [view, 'open'],
    [view.navigator, 'sendBeacon'],
    [view.URL, 'createObjectURL'],
  ]) {
    const does = owner[name];
    owner[name] = (...args) => {
      goesBeyond();
      return does.apply(owner, args);
    };
  }
  for (const name of ['input', 'change', 'blur', 'focusout']) {
    view.addEventListener(
      name,
      (e) => {
        // Why: a page taken away loses the focus, which its scripts would take for its reader leaving a field. And a
        // calendar or a searchable list fills its field by a script, right after its reader's click.
        if (record.left) e.stopImmediatePropagation();
        else if (['input', 'change'].includes(name)) {
          noteTyping(frame, record, e.target, e.isTrusted || Date.now() - record.acted < 1000);
        }
      },
      true,
    );
  }
  for (const name of ['pointerdown', 'keydown', 'click']) {
    view.addEventListener(
      name,
      (e) => {
        if (e.isTrusted) record.acted = Date.now();
      },
      true,
    );
  }
  view.addEventListener('click', (e) => e.isTrusted && noteClick(frame, record, e.target), true);
}

/**
 * The words typed in a field; null for one that only offers choices
 */
function typedText(field) {
  if (field.matches('select, [type="checkbox"], [type="radio"]')) return null;
  return (field.value ?? field.textContent).trim();
}

/**
 * Take the answer to a write: what its reader had set before it left is saved if it was accepted. Why: a choice may be
 * sent under another form, so any accepted write is taken for its own; a text is looked for, and one not found may
 * have been sent all the same, unless a refused write showed that its page sends it as it is.
 */
function noteAnswer(record, carried, accepted, body) {
  for (const [field, entry] of carried) {
    if (record.unsaved.get(field) !== entry) continue;
    const text = typedText(field);
    const found = text === null || holdsValue(String(body ?? ''), text);
    if (!accepted) entry.refused ||= found;
    else if (text === null ? !entry.refused : found) record.unsaved.delete(field);
    else entry.doubtful = !entry.refused;
  }
}

// Why: a text found inside a longer one was not sent.
function holdsValue(body, text) {
  const bare = /^\d+$/.test(text) && new RegExp(`(?<=[:,[]\\s*)${text}(?=\\s*[,\\]}])`).test(body);
  const quoted = JSON.stringify(text);
  const forms = [quoted, JSON.stringify(quoted).slice(1, -1), `'${text.replaceAll("'", "''")}'`];
  return bare || forms.some((form) => body.includes(form));
}

/**
 * The texts its reader wrote in a page that it has not sent, as far as can be told. Why: a field emptied or taken away
 * by its page once saved holds nothing any more.
 */
function draftsOf(frame) {
  const { unsaved } = dashboardRecords.get(frame);
  return [...unsaved.keys()].filter((field) => field.isConnected && typedText(field));
}

// Why: what is written there is no filter, whether or not the page has a way to save it.
function isComment(field) {
  return field.isContentEditable || field.tagName === 'TEXTAREA';
}

/**
 * Whether taking a page away would lose something its reader set: not saved, as far as can be told, nor put back
 */
function wouldLose({ frame }) {
  const { unsaved, wrote } = dashboardRecords.get(frame);
  const { controls } = startOfDashboard(frame);
  const kept = new Set(toPutBack(changedInDashboard({ frame })).set.map(({ key }) => key));
  // Why: a text brought back to what it was is no loss.
  const safe = dashboardControls(frame.contentDocument).filter(
    ({ control, key }) => key && (kept.has(key) || controls.get(key) === JSON.stringify(control.value)),
  );
  const found = new Set(safe.map(({ control }) => control));
  const chosen = [...unsaved.keys()].some((field) => field.isConnected && typedText(field) === null);
  return (wrote && chosen) || draftsOf(frame).some((field) => !found.has(field));
}

/**
 * Note that a page writes, and what its reader had set by then. Why: which of its fields it saved cannot be told for
 * sure, so none is played again after.
 */
function noteWrite(record) {
  if (record.clicked) record.beyond.add(record.clicked);
  if (record.acted || record.changed.size) record.wrote = true;
  return [...record.unsaved];
}

function noteTyping(frame, record, field, byReader) {
  const key = dashboardControls(frame.contentDocument).find(({ control }) => control === field)?.key;
  if (key) record.changed.add(key);
  if (!byReader) return;
  // Why: leaving a field says once more that it changed, after the page may have saved it.
  const value = `${field.checked}${field.value ?? field.textContent}`;
  if (record.values.get(field) !== value) record.unsaved.set(field, {});
  record.values.set(field, value);
  if (key && !record.start) record.touched.add(key);
}

function noteClick(frame, record, target) {
  if (!record.start) record.before ??= readDashboard(frame);
  if (target.closest(DASHBOARD_TABS)) record.turned = true;
  const choice = dashboardChoices(frame.contentDocument).find(({ buttons }) =>
    buttons.some(({ button }) => button.contains(target)),
  );
  record.clicked = choice?.buttons.find(({ button }) => button.contains(target)).key;
  if (!record.start) for (const { key } of choice?.buttons ?? []) record.touched.add(key);
}

/**
 * Keep the record of the page a frame holds, for each page it goes through. Why: what is put on a page is dropped with
 * it. The next one exists one task after it is left. In Chromium none of its scripts has run by then: an error thrown
 * by the very first one is seen. Safari may have loaded a short page whole: loadDashboardFrame then takes it as it is.
 */
function followPages(frame) {
  frame.contentWindow.addEventListener('pagehide', () => {
    const next = new MessageChannel();
    next.port1.onmessage = () => recordPage(frame);
    next.port2.postMessage(null);
  });
}

/**
 * Begin the record of the page a frame now holds, unless it has one
 */
function recordPage(frame, { late = false } = {}) {
  const page = frame.contentDocument;
  if (!frame.isConnected || (page && dashboardRecords.get(frame)?.page === page)) return;
  const record = {
    page,
    late,
    errors: [],
    waiting: 0,
    unanswered: false, // whether it was waited for too long
    touched: new Set(), // the keys its reader changed before its start was known
    beyond: new Set(), // the keys of the buttons seen doing more than choosing
    changed: new Set(), // the keys of the fields changed since it was loaded
    unsaved: new Map(), // the fields its reader changed and that it has not saved, as far as can be told, each with
    // whether a write of it was refused, and whether one may have saved it
    values: new WeakMap(), // what its reader last put in each field
    wrote: false, // whether it wrote something after a change or a click
  };
  dashboardRecords.set(frame, record);
  if (!page) return;
  watchPage(frame, record);
  followPages(frame);
}

/**
 * Learn what a page just loaded starts from, once it is still
 */
async function learnStart(frame) {
  const record = dashboardRecords.get(frame);
  await stillDashboard(frame);
  if (frame.isConnected && dashboardRecords.get(frame) === record) record.start = startOfDashboard(frame);
}

/**
 * Load a dashboard's page in a frame laid under the one shown, out of reach of the pointer and of the focus. Resolves
 * once it is loaded, to the frame and to when the page is still; rejects if it never loads. `onPage` is told of each
 * page the frame goes through.
 */
async function loadDashboardFrame(address, title, onPage) {
  const frame = document.createElement('iframe');
  frame.className = 'dashboard-frame';
  frame.title = title;
  frame.inert = true;
  document.getElementById('dashboardStage').append(frame);
  followPages(frame);
  let still;
  const loaded = new Promise((resolve, reject) => {
    setTimeout(() => reject(new Error('Dashboard not loaded in time')), DASHBOARD_TIMEOUT);
    frame.addEventListener('load', () => {
      const page = frame.contentDocument;
      if (page?.URL === 'about:blank') return;
      recordPage(frame, { late: true });
      keepLinksOut(frame);
      if (page) still = learnStart(frame);
      if (page) onPage(frame);
      resolve();
    });
  });
  frame.src = address;
  try {
    await loaded;
  } catch (error) {
    frame.remove();
    throw error;
  }
  return { frame, still };
}

/**
 * Wait until a page has stopped changing, a few seconds at most besides those spent waiting for the answers it asked
 * for, and half a minute at most in all
 */
function stillDashboard(frame, quiet = 300) {
  const record = dashboardRecords.get(frame);
  return new Promise((resolve) => {
    let quietSince = Date.now();
    const started = quietSince;
    let looked = started;
    let asking = 0; // how long it waited for answers
    const changes = new MutationObserver(() => {
      quietSince = Date.now();
    });
    changes.observe(frame.contentDocument, { subtree: true, childList: true, attributes: true, characterData: true });
    const timer = setInterval(() => {
      const waited = Date.now() - started;
      if (record.waiting) quietSince = Date.now();
      if (record.waiting && !record.unanswered) asking += Date.now() - looked;
      looked = Date.now();
      // Why: a request that is never answered is waited for only once.
      if (record.waiting && waited >= 30000) record.unanswered = true;
      // Why: a page takes a moment to show an answer, and what it asked for before its record began is not known.
      const needed = record.late || asking ? Math.max(quiet, 1000) : quiet;
      const isLate = waited - asking >= 8000 || waited >= 30000;
      if (Date.now() - quietSince < needed && !isLate && frame.isConnected) return;
      clearInterval(timer);
      changes.disconnect();
      resolve();
    }, 50);
  });
}

// Why: a link of the dashboard that leads elsewhere would open the rest of Autometa, or another site, in the panel.
function keepLinksOut(frame) {
  frame.contentDocument?.addEventListener(
    'click',
    (e) => {
      const link = e.target.closest?.('a[href]');
      if (!link || link.target) return;
      const [folder] = frame.contentWindow.location.pathname.match(/^\/interactive\/[^/]+\//) ?? [];
      if (link.href.startsWith('http') && !link.href.startsWith(`${window.location.origin}${folder}`)) {
        link.target = '_blank';
        link.rel = 'noopener';
      }
    },
    true,
  );
}
