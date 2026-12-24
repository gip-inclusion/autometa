/**
 * A dashboard open beside the conversation: a same-origin iframe that says what it displays when a message is sent,
 * and takes the new version of its files, once they are served, without a visible reload.
 * The address says which one is open (dashboard-address.js), and nothing else does.
 * Depends on: dashboard-address.js (dashboardInAddress), render.js (showError),
 *             stream.js (currentConversationId, turnState)
 */

let openedDashboard = null; // { slug, title, search, state, persists, frame, files, print, seen, tries, busy, offered, asked, warned }
let dashboardLook = null; // the timer of the next look at what is served

// What is known of the page a frame holds now, one record per page: see followPages
const dashboardRecords = new WeakMap();

const DASHBOARD_TIMEOUT = 20000;

function dashboardBase(slug) {
  return `/interactive/${slug}/`;
}

// Why: what its reader set in the dashboard of a conversation, and where it is scrolled, is this tab's alone.
function dashboardStorageKey(convId) {
  return `autometa-dashboard:${convId}`;
}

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

function isDisplayed(element) {
  return element.getClientRects().length > 0;
}

function dashboardControls(page) {
  const unread = ['hidden', 'password', 'file', 'button', 'submit', 'reset', 'image'];
  return [...page.querySelectorAll('input, select, textarea')]
    .filter((control) => !unread.includes(control.type))
    .map((control) => {
      const choice = ['checkbox', 'radio'].includes(control.type) ? `=${control.value}` : '';
      const named = control.name || labelText(control);
      // Why: a field that nothing names could only be found again by its rank, which a new version may shift.
      return { control, key: control.id || (named ? named + choice : null) };
    });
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
  const keys = choices.flatMap(({ buttons }) => buttons.map(({ key }) => key));
  const seen = new Set();
  const twice = new Set(keys.filter((key) => seen.has(key) || !seen.add(key)));
  // Why: of two buttons that nothing tells apart, the wrong one could be clicked.
  for (const { buttons } of choices) for (const found of buttons) if (twice.has(found.key)) found.key = null;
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
    search: view.location.search,
    hash: view.location.hash,
    controls: dashboardControls(frame.contentDocument).map(({ control, key }) => ({
      key,
      chosen: ['checkbox', 'radio'].includes(control.type)
        ? control.checked
        : control.multiple && control.options
          ? [...control.selectedOptions].map((option) => option.value)
          : control.value,
      label: isDisplayed(control) ? controlName(control).slice(0, 200) : '',
      text: controlText(control).slice(0, 300),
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
  const { beyond } = dashboardRecords.get(frame);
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
    set: state.controls.filter(
      ({ key, chosen }) => key && start.controls.has(key) && start.controls.get(key) !== JSON.stringify(chosen),
    ),
    pressed: changed.filter(wholly).map(({ buttons }) => buttons.filter(({ key }) => key)),
    turned: state.tabs.filter((tab) => !start.tabs.includes(tab)),
  };
}

// Why: a dashboard that saves what is set in it reads it back itself; replaying it would save it again. One that has
// not said whether it does is taken for one that does.
function toPutBack(opened, state) {
  return opened.persists === false ? state : { ...state, set: [], pressed: [] };
}

function fieldBeingUsed(frame) {
  const focused = document.activeElement === frame ? frame.contentDocument.activeElement : null;
  const isField = 'input:not([type="button"], [type="submit"], [type="reset"], [type="image"]), select, textarea';
  return focused?.isContentEditable || focused?.matches(isField) ? focused : null;
}

/**
 * Whether taking a page away could lose, or save half of, what its reader is writing in it
 */
function isHeldByReader(opened) {
  if (opened.persists === false) return false;
  const { set, pressed } = changedInDashboard(opened);
  return Boolean(
    fieldBeingUsed(opened.frame) || dashboardRecords.get(opened.frame).unnamed || set.length || pressed.length,
  );
}

/**
 * Click the buttons of a group until they are selected as they were, each once at most
 */
async function pressButtons(frame, wanted) {
  const clicked = new Set();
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
 * Put back in a page what its reader had changed: tabs and buttons first, which may show other fields, then the
 * fields. A value the page no longer offers is left out.
 */
async function restoreDashboard(frame, state) {
  const page = frame.contentDocument;
  for (const { tab, name, active } of dashboardTabs(page)) {
    const leaves = tab.tagName === 'A' && !(tab.getAttribute('href') ?? '#').startsWith('#');
    if (!active && !leaves && state.turned.includes(name)) tab.click();
  }
  for (const wanted of state.pressed) await pressButtons(frame, wanted);
  const saved = new Map(state.set.map((control) => [control.key, control.chosen]));
  for (const { control, key } of dashboardControls(page)) {
    const chosen = saved.get(key);
    if (chosen === undefined) continue;
    if (typeof chosen === 'boolean') {
      if (control.checked === chosen) continue;
      control.checked = chosen;
    } else if (Array.isArray(chosen)) {
      const options = [...(control.options ?? [])];
      if (options.every((option) => option.selected === chosen.includes(option.value))) continue;
      for (const option of options) option.selected = chosen.includes(option.value);
    } else {
      if (control.value === chosen) continue;
      if (control.options && ![...control.options].some((option) => option.value === chosen)) continue;
      control.value = chosen;
    }
    control.dispatchEvent(new Event('input', { bubbles: true }));
    control.dispatchEvent(new Event('change', { bubbles: true }));
  }
}

function scrollDashboard(frame, [left, top]) {
  frame.contentWindow.scrollTo({ left, top, behavior: 'instant' });
}

/**
 * What a message sent now says of the dashboard beside it; undefined when none is open
 */
function displayedDashboard() {
  const opened = openedDashboard;
  if (!opened) return undefined;
  let state = opened.state;
  try {
    if (opened.frame) state = readDashboard(opened.frame);
  } catch (error) {
    // Why: a page gone elsewhere cannot be read; the message leaves with what was last known of it.
    console.warn('Dashboard not readable:', error);
  }
  return {
    slug: opened.slug,
    params: [...new URLSearchParams(state?.search ?? opened.search)].slice(0, 20),
    tabs: state?.tabs ?? [],
    controls: [
      ...(state?.controls ?? []),
      ...(state?.choices ?? []).map(({ label, buttons }) => ({
        label,
        text: buttons
          .filter(({ selected }) => selected)
          .map(({ name }) => name)
          .join(', '),
      })),
    ]
      .filter((control) => control.label && control.text)
      .slice(0, 20)
      .map((control) => [control.label, control.text]),
  };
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
  return (
    /"sql"/.test(body) &&
    (!/"sql"\s*:\s*"(\\n|\s)*(select|with)\b/i.test(body) || /\b(insert|update|delete|merge)\b/i.test(body))
  );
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
    if (writes) goesBeyond();
    const answer = pageFetch.apply(view, args);
    record.waiting++;
    answer.then(
      (response) => {
        record.waiting--;
        if (!response.ok) record.errors.push(`${response.status} ${response.url.split('?')[0]}`);
        else if (writes) noteSaved(record, args[1]?.body);
      },
      () => {
        record.waiting--;
      },
    );
    return answer;
  };
  const { open: pageOpen, send: pageSend } = view.XMLHttpRequest.prototype;
  const asked = new WeakMap();
  view.XMLHttpRequest.prototype.open = function (method, ...rest) {
    if (mayWrite(rest[0], { method })) goesBeyond();
    asked.set(this, { address: rest[0], method });
    return pageOpen.call(this, method, ...rest);
  };
  view.XMLHttpRequest.prototype.send = function (body) {
    const { address, method } = asked.get(this) ?? {};
    if (mayWrite(address, { method, body })) {
      this.addEventListener('load', () => this.status < 400 && noteSaved(record, body));
    }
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
        else if (['input', 'change'].includes(name) && (e.isTrusted || Date.now() - record.acted < 1000)) {
          noteTyping(frame, record, e.target);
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
 * Take as saved what a page sent once it was accepted: the words it holds, and every choice, whose value may be sent
 * under another form
 */
function noteSaved(record, body) {
  for (const field of record.unsaved) {
    const text = typedText(field);
    const unread = text === null || typeof body !== 'string';
    if (unread || body.includes(JSON.stringify(text).slice(1, -1))) record.unsaved.delete(field);
  }
}

/**
 * Whether a page holds something its reader set that it has not saved. Why: a field emptied or taken away by its page
 * once saved holds nothing any more.
 */
function hasUnsaved(frame) {
  return [...dashboardRecords.get(frame).unsaved].some((field) => field.isConnected && typedText(field) !== '');
}

function noteTyping(frame, record, field) {
  record.unsaved.add(field);
  const key = dashboardControls(frame.contentDocument).find(({ control }) => control === field)?.key;
  if (!key) record.unnamed = true;
  else if (!record.start) record.touched.add(key);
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
  const record = { page, late, errors: [], waiting: 0, touched: new Set(), beyond: new Set(), unsaved: new Set() };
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

function isDashboardKnown(opened = openedDashboard) {
  const record = opened?.frame && dashboardRecords.get(opened.frame);
  // Why: for one task after a page is left, the record is still that of the page before.
  return Boolean(record?.start && record.page === opened.frame.contentDocument);
}

/**
 * Load a dashboard's page in a frame laid under the one shown, out of reach of the pointer and of the focus. Resolves
 * once it is loaded, to the frame and to when the page is still; rejects if it never loads.
 */
async function loadDashboardFrame(address, title) {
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
      // Why: a dashboard may lead to its other variants itself.
      if (page && openedDashboard?.frame === frame) putInAddress(openedDashboard.slug, shownVariant());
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
 * Wait until a page has stopped changing and asks for nothing more, a few seconds at most
 */
function stillDashboard(frame, quiet = 300) {
  const record = dashboardRecords.get(frame);
  // Why: what a page asked for before its record began is not counted as waited for.
  const needed = record.late ? Math.max(quiet, 1000) : quiet;
  return new Promise((resolve) => {
    let quietSince = Date.now();
    const started = quietSince;
    const changes = new MutationObserver(() => {
      quietSince = Date.now();
    });
    changes.observe(frame.contentDocument, { subtree: true, childList: true, attributes: true, characterData: true });
    const timer = setInterval(() => {
      if (record.waiting) quietSince = Date.now();
      if (Date.now() - quietSince < needed && Date.now() - started < 8000 && frame.isConnected) return;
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
      if (!link || link.target || !openedDashboard) return;
      const base = new URL(dashboardBase(openedDashboard.slug), window.location.origin).href;
      if (link.href.startsWith('http') && !link.href.startsWith(base)) {
        link.target = '_blank';
        link.rel = 'noopener';
      }
    },
    true,
  );
}

// =============================================================================
// Opening and closing
// =============================================================================

/**
 * What is served of a dashboard: its title and the mark of each of its files; null when the server cannot say
 */
async function servedDashboard(slug) {
  try {
    const response = await fetch(`/api/dashboards/${encodeURIComponent(slug)}/version`, { cache: 'no-store' });
    if (response.status === 404) return { missing: true };
    return response.ok ? await response.json() : null;
  } catch (error) {
    console.warn('Dashboard version not readable:', error);
    return null;
  }
}

/**
 * Take what the server says of a dashboard, which may have changed since it was opened
 */
function learnDashboard(opened, { title, owner, files, persists }) {
  Object.assign(opened, { title, persists });
  // Why: the first version known is the one shown, as far as can be told.
  if (!opened.print) Object.assign(opened, { files, print: JSON.stringify(files) });
  document.getElementById('dashboardTitle').textContent = title;
  document.getElementById('dashboardOwner').textContent = `Par ${owner}`;
  if (opened.frame) opened.frame.title = title;
}

/**
 * Have the browser take again files it may keep out of date, so that the next page gets the ones now served and an
 * ordinary visit keeps its caches
 */
function refreshKeptFiles(addresses) {
  // Why: a stylesheet or a script answers by a redirection to the storage; that answer alone is kept, and it is
  // not followed, which the storage could refuse to a script.
  return Promise.allSettled(
    addresses.map((url) => fetch(url, { cache: 'reload', redirect: 'manual' }).then((response) => response.blob())),
  );
}

/**
 * Among the files of a dashboard, the addresses its page asked for, whatever follows their name
 */
function askedFiles({ slug, frame }, paths) {
  const files = new Set(paths.map((path) => dashboardFile(slug, path)));
  const asked = frame.contentWindow.performance.getEntriesByType('resource').map(({ name }) => name);
  return [...new Set(asked)].filter((name) => files.has(name.split('?')[0]));
}

/**
 * Among the files of a dashboard, those the browser keeps: before a page is opened, only these can be out of date
 */
async function keptFiles(slug, paths) {
  const looks = paths.map(async (path) => {
    const address = dashboardFile(slug, path);
    const options = { cache: 'only-if-cached', mode: 'same-origin', redirect: 'manual' };
    const kept = await fetch(address, options).catch(() => null);
    kept?.body?.cancel();
    return kept?.ok || kept?.type === 'opaqueredirect' ? address : null;
  });
  return (await Promise.all(looks)).filter(Boolean);
}

function dashboardFile(slug, path) {
  const encoded = path.split('/').map(encodeURIComponent).join('/');
  return new URL(dashboardBase(slug) + encoded, window.location.origin).href;
}

/**
 * Say in the address which dashboard is open, null for none: a reload, a bookmark or a link sent brings it back
 */
function putInAddress(slug, variant = null) {
  const address = new URL(window.location.href);
  for (const [name, value] of Object.entries({ tdb: slug, q: variant })) {
    if (value) address.searchParams.set(name, value);
    else address.searchParams.delete(name);
  }
  // Why: htmx restores on Back and Forward only an entry whose state it marked.
  window.history.replaceState(window.history.state, '', address);
}

/**
 * Give the conversation another width while the paragraph at the top of the view stays where it is
 */
function keepParagraphInPlace(change) {
  const thread = document.querySelector('.chat-main');
  const top = thread?.getBoundingClientRect().top;
  const inView = (element) =>
    [...element.children].find(
      (child) =>
        child.getBoundingClientRect().bottom > top &&
        !child.matches('button') &&
        !window.getComputedStyle(child).display.startsWith('inline'),
    );
  let read = null;
  for (let next = document.getElementById('chatOutput'); next; next = inView(next)) read = next;
  const before = read?.getBoundingClientRect().top;
  change();
  if (thread && read) thread.scrollTop += read.getBoundingClientRect().top - before;
}

function showDashboardView(name) {
  document.getElementById('section-explorations').dataset.view = name;
  for (const button of document.querySelectorAll('#dashboardSwitch button')) {
    button.setAttribute('aria-pressed', String(button.dataset.view === name));
  }
}

function dashboardNote(text, { offer = false, anyway = false } = {}) {
  const note = document.getElementById('dashboardNote');
  if (!note) return;
  if (note.textContent !== text) note.textContent = text;
  const show = document.getElementById('dashboardShowNew');
  show.hidden = !offer;
  show.textContent = anyway ? 'Afficher quand même' : 'Afficher';
  show.ariaLabel = anyway ? 'Afficher quand même la nouvelle version' : 'Afficher la nouvelle version';
}

/**
 * Open a dashboard beside the conversation. Resolves to whether it is one the server knows.
 */
async function openDashboard(slug, { title = '', search = '', state = null, view = 'conversation', known } = {}) {
  const opened = { slug, title, search, state, frame: null, busy: true };
  clearDashboardStage();
  openedDashboard = opened;
  putInAddress(slug, shownVariant());
  document.getElementById('dashboardTitle').textContent = title || 'Tableau de bord';
  document.getElementById('dashboardOwner').textContent = '';
  document.getElementById('dashboardOpen').href = dashboardBase(slug) + search;
  dashboardNote('Chargement…');
  keepParagraphInPlace(() => {
    document.getElementById('section-explorations').classList.add('with-dashboard');
    showDashboardView(view);
  });

  const served = known ?? (await servedDashboard(slug));
  if (openedDashboard !== opened) return true;
  if (served?.missing) {
    closeDashboard();
    return false;
  }
  if (served) {
    learnDashboard(opened, served);
    await refreshKeptFiles(await keptFiles(slug, served.recent));
    if (openedDashboard !== opened) return true;
  } else {
    lookAtDashboard();
  }
  keepOpenedDashboard();

  try {
    const { frame, still } = await loadDashboardFrame(
      dashboardBase(slug) + (state?.search ?? search) + (state?.hash ?? ''),
      opened.title,
    );
    if (openedDashboard !== opened) return true;
    const kept = state && toPutBack(opened, state);
    // Why: a page opened for the first time is shown at once; one that is put back as it was, once it is.
    if (kept && [...kept.set, ...kept.pressed, ...kept.turned, ...kept.scroll].some(Boolean)) {
      await still;
      await restoreDashboard(frame, kept);
      await stillDashboard(frame);
      if (openedDashboard !== opened) return true;
      scrollDashboard(frame, kept.scroll);
    }
    opened.frame = frame;
    frame.inert = false;
    frame.classList.add('is-shown');
    dashboardNote('');
    await still;
  } catch (error) {
    console.warn('Dashboard not opened:', error);
    if (openedDashboard === opened) dashboardNote('Le tableau de bord ne se charge pas.');
  }
  opened.busy = false;
  return true;
}

/**
 * Which variant of a multi-source dashboard is open, null for the others
 */
function shownVariant() {
  const { frame, state, search } = openedDashboard;
  return new URLSearchParams(frame ? frame.contentWindow.location.search : (state?.search ?? search)).get('q');
}

function clearDashboardStage() {
  document.getElementById('dashboardStage')?.replaceChildren();
  openedDashboard = null;
}

function closeDashboard() {
  keepParagraphInPlace(() => {
    clearDashboardStage();
    document.getElementById('section-explorations').classList.remove('with-dashboard');
  });
  if (currentConversationId) sessionStorage.removeItem(dashboardStorageKey(currentConversationId));
  putInAddress(null);
}

/**
 * Keep what the reader set in the open dashboard for the page that comes next: a reload, or the conversation that a
 * first message creates
 */
function keepOpenedDashboard() {
  const opened = openedDashboard;
  if (!opened || !currentConversationId) return;
  try {
    if (opened.frame) opened.state = toPutBack(opened, changedInDashboard(opened));
    const { slug, title, search, state } = opened;
    sessionStorage.setItem(
      dashboardStorageKey(currentConversationId),
      JSON.stringify({ slug, title, search: state?.search ?? search, state }),
    );
  } catch (error) {
    console.warn('Filters of the open dashboard not kept:', error);
  }
}

/**
 * Open the dashboard the address names, as this tab left it if it did
 */
async function initDashboardPanel() {
  openedDashboard = null;
  const asked = new URLSearchParams(dashboardInAddress());
  const slug = asked.get('tdb');
  if (!slug || !document.getElementById('dashboardPanel')) return;
  const variant = asked.get('q');
  const kept = currentConversationId && JSON.parse(sessionStorage.getItem(dashboardStorageKey(currentConversationId)));
  const same = kept?.slug === slug && new URLSearchParams(kept.search).get('q') === variant;
  const as = same ? kept : { search: variant ? `?${new URLSearchParams({ q: variant })}` : '' };
  if (!(await openDashboard(slug, as))) showError('Ce tableau de bord est introuvable.');
}

/**
 * Let go of the panel before the page changes; htmx keeps a copy of what is left of it
 */
function leaveDashboard() {
  if (!openedDashboard) return;
  keepOpenedDashboard();
  clearDashboardStage();
  document.getElementById('section-explorations')?.classList.remove('with-dashboard');
}

window.addEventListener('pagehide', keepOpenedDashboard);
// Why: htmx puts back the page of the entries it marked, which opens what they name; the others keep the page.
window.addEventListener('popstate', (e) => {
  if (e.state?.htmx || !document.getElementById('dashboardPanel')) return;
  const asked = new URLSearchParams(dashboardInAddress());
  if (!asked.has('tdb')) {
    if (openedDashboard) closeDashboard();
  } else if (openedDashboard?.slug !== asked.get('tdb') || shownVariant() !== asked.get('q')) {
    initDashboardPanel();
  }
});
document.body.addEventListener('htmx:beforeHistorySave', leaveDashboard);
document.body.addEventListener('htmx:beforeSwap', (e) => {
  if (e.target.id === 'main' && e.detail.shouldSwap) leaveDashboard();
});

document.addEventListener('click', async (e) => {
  if (e.target.closest('#dashboardClose')) return closeDashboard();
  if (e.target.closest('#dashboardShowNew')) {
    openedDashboard.asked = true;
    dashboardNote('Mise à jour…');
    return watchDashboard();
  }
  const view = e.target.closest('#dashboardSwitch button')?.dataset.view;
  if (view) return showDashboardView(view);

  const outside = e.target.closest('#dashboardOpen');
  if (outside && openedDashboard?.frame) {
    const { pathname, search, hash } = openedDashboard.frame.contentWindow.location;
    outside.href = pathname + search + hash;
  }

  const link = e.target.closest('#chatOutput a[href]');
  if (!link || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey || e.defaultPrevented) return;
  const address = new URL(link.href, window.location.href);
  const slug = address.pathname.match(/^\/interactive\/([a-z0-9_-]+)(?:\/(?:index\.html)?)?$/)?.[1];
  if (!slug || address.origin !== window.location.origin || !document.getElementById('dashboardPanel')) return;
  e.preventDefault();
  if (openedDashboard?.slug === slug && address.searchParams.get('q') === shownVariant()) {
    return showDashboardView('dashboard');
  }
  const known = await servedDashboard(slug);
  if (!link.isConnected) return;
  if (!known?.missing) return openDashboard(slug, { search: address.search, view: 'dashboard', known });
  // Why: a folder that no dashboard declares is still served; it opens where the link would have opened it.
  if (!window.open(link.href, '_blank')) showError("Votre navigateur a bloqué l'ouverture du lien dans un onglet.");
});

// =============================================================================
// Following the files
// =============================================================================

/**
 * Files of a dashboard have reached the storage: said by the conversation's stream while a turn runs
 */
function dashboardChanged(slug) {
  if (openedDashboard?.slug === slug) lookAtDashboard();
}

// Why: files written one after the other make one update. The server looks for them every two seconds: past that, with
// nothing more announced, they are all there.
function lookAtDashboard() {
  clearTimeout(dashboardLook);
  dashboardLook = setTimeout(watchDashboard, 2500);
}

// Why: the stream closes with its turn, whose last files may reach the storage just after.
function lookAfterTurn() {
  lookAtDashboard();
  setTimeout(watchDashboard, 10000);
}

// Why: a tab put to sleep may have missed both the turn and its last files.
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) lookAtDashboard();
});

async function watchDashboard() {
  const opened = openedDashboard;
  if (!opened) return;
  if (opened.busy || !isDashboardKnown(opened)) {
    if (opened.busy || opened.frame) lookAtDashboard();
    return;
  }
  opened.busy = true;
  try {
    const served = await servedDashboard(opened.slug);
    if (openedDashboard !== opened) return;
    if (!served?.files) {
      opened.tries = (opened.tries ?? 0) + 1;
      if (opened.tries < 3) lookAtDashboard();
      return;
    }
    learnDashboard(opened, served);
    const print = JSON.stringify(served.files);
    if (print === opened.print) {
      if (opened.offered || opened.asked) dashboardNote('');
      Object.assign(opened, { offered: false, asked: false, warned: false });
      return;
    }
    if (print !== opened.seen) Object.assign(opened, { seen: print, tries: 0 });
    if (await updateDashboard(opened, served)) {
      Object.assign(opened, { print, offered: false, asked: false, warned: false });
    } else if (openedDashboard === opened && opened.asked) {
      lookAtDashboard();
    } else if (openedDashboard === opened) {
      opened.offered = isDashboardKnown(opened) && isHeldByReader(opened);
      const said = opened.warned ? 'Vos changements non enregistrés seront perdus' : 'Nouvelle version disponible';
      dashboardNote(opened.offered ? said : '', { offer: opened.offered, anyway: opened.warned });
      if (!opened.offered) lookAtDashboard();
    }
  } catch (error) {
    console.warn('Dashboard not updated:', error);
    if (openedDashboard !== opened) return;
    opened.tries++;
    lookAtDashboard();
    // Why: a version that fails is not tried again until it changes; one that could not be fetched is, twice.
    if (!(error instanceof BrokenDashboard) && opened.tries < 3) return;
    Object.assign(opened, { print: opened.seen, offered: false, asked: false, warned: false });
    dashboardNote("La nouvelle version ne s'affiche pas correctement : la précédente reste affichée.");
  } finally {
    opened.busy = false;
  }
}

/**
 * Show the files now served: a stylesheet is swapped in the page, anything else brings a new page. Resolves to whether
 * they are shown; they are not while their reader holds the page.
 */
async function updateDashboard(opened, served) {
  const known = opened.files;
  const changed = [...new Set([...Object.keys(known), ...Object.keys(served.files)])].filter(
    (path) => known[path] !== served.files[path],
  );
  const changedSheets = () =>
    changed.map((path) => {
      const address = path.endsWith('.css') && served.files[path] && dashboardFile(opened.slug, path);
      const links = [...opened.frame.contentDocument.querySelectorAll('link[rel~="stylesheet"]')];
      return { mark: served.files[path], links: links.filter((link) => link.href.split('?')[0] === address) };
    });
  const inPlace = (sheets) => sheets.every((sheet) => sheet.links.length);
  if (!inPlace(changedSheets()) && !opened.asked && isHeldByReader(opened)) return false;
  dashboardNote('Mise à jour…');
  await refreshKeptFiles(askedFiles(opened, changed));
  if (openedDashboard !== opened) return false;
  const sheets = changedSheets();
  if (inPlace(sheets)) await swapStylesheets(sheets);
  else if (!(await swapFrames(opened))) return false;
  if (openedDashboard !== opened) return false;
  opened.files = served.files;
  dashboardNote('');
  return true;
}

function swapStylesheets(sheets) {
  return Promise.all(
    sheets.flatMap(({ mark, links }) =>
      links.map(
        (link) =>
          new Promise((resolve, reject) => {
            const fresh = link.cloneNode();
            fresh.href = `${link.href.split('?')[0]}?v=${mark}`;
            fresh.addEventListener('load', () => {
              link.remove();
              resolve();
            });
            fresh.addEventListener('error', () => {
              fresh.remove();
              reject(new Error('Stylesheet not loaded'));
            });
            link.after(fresh);
          }),
      ),
    ),
  );
}

class BrokenDashboard extends Error {}

/**
 * Whether a new page fails where the one shown did not: an error it did not have, or nothing displayed any more
 */
function isBroken(frame, old) {
  const already = [...dashboardRecords.get(old).errors];
  for (const error of dashboardRecords.get(frame).errors) {
    const known = already.indexOf(error);
    if (known === -1) return true;
    already.splice(known, 1);
  }
  const text = (shown) => shown.contentDocument?.body?.innerText.trim();
  return !text(frame) && Boolean(text(old));
}

/**
 * Load the new version under the one shown, bring it to the same state, then let it take its place. Resolves to whether
 * it did: not if its reader went to another page meanwhile, or began to write in one that saves.
 */
async function swapFrames(opened) {
  const old = opened.frame;
  const record = dashboardRecords.get(old);
  // Why: asking for the new version leaves the field being typed in; the page saves it, then the new one reads it.
  if (opened.asked) await stillDashboard(old, 1000);
  // Why: what the page did not save goes with it; its reader is told once, then their second click is their answer.
  if (openedDashboard === opened && opened.asked && opened.persists !== false && !opened.warned && hasUnsaved(old)) {
    Object.assign(opened, { asked: false, warned: true });
    return false;
  }
  const { pathname, search, hash } = old.contentWindow.location;
  const page = await fetch(pathname + search, { cache: 'reload' });
  if (!page.ok) throw new Error(`Dashboard page answered ${page.status}`);
  if (openedDashboard !== opened) return false;
  const { frame, still } = await loadDashboardFrame(pathname + search + hash, opened.title);
  try {
    await still;
    // Why: the reader may go on using the page shown meanwhile; what they set last is what the new one takes.
    let applied = null;
    for (let round = 0; round < 3 && openedDashboard === opened; round++) {
      const state = toPutBack(opened, changedInDashboard(opened));
      const set = JSON.stringify([state.set, state.pressed, state.turned]);
      if (set === applied) break;
      applied = set;
      await restoreDashboard(frame, state);
      await stillDashboard(frame);
    }
    const stays = openedDashboard === opened && dashboardRecords.get(old) === record;
    if (stays && opened.asked && opened.persists !== false && fieldBeingUsed(old)) opened.asked = false;
    if (!stays || (!opened.asked && isHeldByReader(opened))) {
      frame.remove();
      return false;
    }
    if (isBroken(frame, old)) {
      throw new BrokenDashboard(`Broken version: ${dashboardRecords.get(frame).errors.join(' ; ')}`);
    }

    scrollDashboard(frame, readDashboard(old).scroll);
    const focused = document.activeElement === old ? old.contentDocument.activeElement : null;
    const key = focused && dashboardControls(old.contentDocument).find(({ control }) => control === focused)?.key;
    record.left = true;
    frame.inert = false;
    old.inert = true;
    old.classList.replace('is-shown', 'is-leaving');
    opened.frame = frame;
    if (key) {
      const same = dashboardControls(frame.contentDocument).find((found) => found.key === key);
      same?.control.focus({ preventScroll: true });
    }
    frame.classList.add('is-shown');
    const fade = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 180;
    await frame.animate([{ opacity: 0 }, { opacity: 1 }], { duration: fade }).finished;
    old.remove();
    return true;
  } catch (error) {
    frame.remove();
    throw error;
  }
}
