/**
 * A dashboard open beside the conversation: a same-origin iframe that says what it displays when a message is sent,
 * and takes the new version of its files, once they are served, without a visible reload.
 * The address says which one is open (dashboard-address.js), and nothing else does.
 * Depends on: dashboard-address.js (dashboardInAddress, placeDashboard), menu.js (keepParagraphInPlace),
 *             dashboard-page.js (the page in its frame),
 *             render.js (showError), stream.js (caughtUp, currentConversationId, turnState)
 */

let openedDashboard = null; // { slug, title, search, state, persists, frame, files, print, seen, tries, busy, offered, asked, warned, lacks, aside }
let requestTargets = []; // { slug, title } of the dashboards the agent chose for the running request
let panelMoves = 0; // how many times what is open changed, or the agent chose what to open
let awaitedMove = null; // the move of the dashboard of the agent's that is about to open
let dashboardLook = null; // the timer of the next look at what is served

const DASHBOARD_PATH = /^\/interactive\/([a-z0-9_-]+)(?:\/(?:index\.html)?)?$/;

function dashboardBase(slug) {
  return `/interactive/${slug}/`;
}

// Why: what its reader set in the dashboard of a conversation, and where it is scrolled, is this tab's alone.
function dashboardStorageKey(convId) {
  return `autometa-dashboard:${convId}`;
}

// =============================================================================
// What a message says of it
// =============================================================================

/**
 * What a message sent now says of the dashboard beside it; undefined when none is open
 */
function displayedDashboard() {
  const opened = openedDashboard;
  if (!opened) return undefined;
  const state = lastState(opened);
  const said = state ? describeDashboard(state) : [];
  return {
    slug: opened.slug,
    params: [...new URLSearchParams(state?.search ?? opened.search)].slice(0, 20),
    tabs: state?.tabs ?? [],
    controls: said.slice(0, 20),
    unsaid: Math.max(0, said.length - 20),
  };
}

/**
 * What its reader set in the open dashboard; what was last known of it when its page went elsewhere, unreadable
 */
function lastState(opened) {
  try {
    if (opened.frame) return changedInDashboard(opened);
  } catch (error) {
    console.warn('Dashboard not readable:', error);
  }
  return opened.state;
}

/**
 * What the message being written says of the open dashboard; nothing while it is set aside
 */
function dashboardOfMessage() {
  return openedDashboard?.aside ? undefined : displayedDashboard();
}

/**
 * The address of what a message says of a dashboard, as its mention links to it: its variant, but none of its filters
 */
function mentionedAddress({ slug, params }) {
  const variant = params.find(([name, value]) => name === 'q' && /^[a-z0-9-]{1,64}$/.test(value))?.[1];
  return dashboardBase(slug) + (variant ? `?q=${variant}` : '');
}

/**
 * What a question asked again says of the open dashboard: something only if that is the one it was asked about, in the
 * same variant
 */
function dashboardAskedAbout(question) {
  const mention = question?.nextElementSibling;
  const link = mention?.matches('.event-dashboard_context') ? mention.querySelector('a') : null;
  const address = question?.dataset.dashboard ?? link?.getAttribute('href');
  const displayed = address && displayedDashboard();
  return displayed && mentionedAddress(displayed) === address ? displayed : null;
}

/**
 * Say above the message being written which dashboard it is about, or that it leaves without the one open; and what
 * the running request changes, when that is not the one open alone
 */
function showMessageTarget() {
  const target = document.getElementById('chatTarget');
  if (!target) return;
  const [first, ...others] = requestTargets;
  const isElsewhere = first && (others.length || first.slug !== openedDashboard?.slug);
  target.hidden = !openedDashboard && !isElsewhere;
  if (target.hidden) return;
  const { title, aside } = openedDashboard ?? {};
  target.classList.toggle('is-aside', Boolean(aside));
  const next = aside ? 'Sans ce tableau' : `Sur : ${title || 'Tableau de bord'}`;
  const running = `Demande en cours : ${others.length ? `${requestTargets.length} tableaux` : first?.title}`;
  const said = [openedDashboard && next, isElsewhere && running].filter(Boolean).join(' · ');
  const text = document.getElementById('chatTargetText');
  // Why: a screen reader says a status again each time it is written, even unchanged.
  if (text.textContent !== said) text.textContent = said;
  text.title = said;
  const toggle = document.getElementById('chatTargetToggle');
  toggle.hidden = !openedDashboard;
  toggle.innerHTML = aside ? 'Le remettre' : '<i class="ri-close-line" aria-hidden="true"></i>';
  toggle.title = aside ? '' : 'Continuer sans ce tableau de bord';
  toggle.ariaLabel = toggle.title || null;
}

function setDashboardAside(aside) {
  if (!openedDashboard) return;
  openedDashboard.aside = aside;
  showMessageTarget();
}

/**
 * Follow the agent when it chooses what a request changes: what it chose is named above the message until the turn
 * ends. For whoever asked, one dashboard opens beside the conversation, and one just created only where none is
 */
function followTargets(blocks) {
  for (const block of blocks) {
    if (block.matches('.event-user')) requestTargets = [];
    if (!block.matches('.event-dashboard_target')) continue;
    const links = block.querySelectorAll('a[href]');
    const isNew = links[0].matches('[data-created]');
    const toFollow = isNewChoice(block);
    if (!isNew) {
      requestTargets = [...links].map((link) => ({ slug: link.pathname.split('/')[2], title: link.textContent }));
    }
    // Why: whoever only reads the conversation, or waits for someone else's answer, keeps the page they chose.
    if (!toFollow || links.length > 1 || !isReaderAsking()) continue;
    if (!isNew || (!openedDashboard && !awaitedMove)) openTarget(links[0]);
  }
  showMessageTarget();
}

// Why: a question still shown as typed bears no author; it is its reader's.
function isReaderAsking() {
  const asked = [...document.querySelectorAll('#chatOutput > .event-user')].at(-1);
  return Boolean(document.getElementById('chatInput')) && (asked?.dataset.author ?? 'Vous') === 'Vous';
}

/**
 * Whether this tab has not followed this choice yet. Why: a reload during the turn brings the choice again, and what
 * its reader closed or opened since is theirs; so is the dashboard named by the address of a page that finds it made.
 */
function isNewChoice(block) {
  const key = `autometa-target:${currentConversationId}`;
  const id = Number(block.dataset.msgId);
  if (id <= Number(sessionStorage.getItem(key))) return false;
  sessionStorage.setItem(key, id);
  return caughtUp || !dashboardInAddress();
}

/**
 * Open the dashboard the agent chose, unless its reader is writing in the one open, or has opened or closed one
 * meanwhile. Why: one it has just created takes a moment to reach the storage.
 */
async function openTarget(link) {
  const slug = link.pathname.split('/')[2];
  const convId = currentConversationId;
  const thread = link.closest('#chatOutput');
  // Why: a dashboard being changed is no longer set aside.
  if (openedDashboard?.slug === slug) return setDashboardAside(false);
  // Why: without the variant of a link, its page shows nothing of it; which one to open is its reader's to say.
  if (link.matches('[data-by-variant]')) return;
  panelMoves++;
  const move = panelMoves;
  awaitedMove = move;
  try {
    for (let tries = 0; tries < 10; tries++) {
      const known = await servedDashboard(slug);
      if (currentConversationId !== convId || !thread.isConnected || known?.missing) return;
      if (panelMoves !== move || isBeingWritten(openedDashboard)) return;
      if (known?.files['index.html']) return openDashboard(slug, { title: link.textContent, known });
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
  } finally {
    if (awaitedMove === move) awaitedMove = null;
  }
}

// Why: many dashboards that save do not say so; one seen saving is taken for one that does.
function mayPersist(opened) {
  return opened.persists !== false || dashboardRecords.get(opened.frame).wrote;
}

/**
 * Whether taking a page away could lose, or save half of, what its reader is writing in it. In a page that is
 * not known to save, only what is being typed and a comment are worth waiting for.
 */
function isHeldByReader(opened) {
  const using = fieldBeingUsed(opened.frame);
  const drafts = draftsOf(opened.frame);
  // Why: put back in another page, a text still being typed would be taken for finished, and saved so.
  if (!mayPersist(opened)) return drafts.includes(using) || (drafts.some(isComment) && wouldLose(opened));
  const { set, pressed, wrote } = changedInDashboard(opened);
  return Boolean(using || wouldLose(opened) || (wrote && (set.length || pressed.length)));
}

// Why: what they are writing there is not worth less than what a link, or the agent, would show in its place.
function isBeingWritten(opened) {
  try {
    return Boolean(opened?.frame && (isHeldByReader(opened) || draftsOf(opened.frame).length));
  } catch (error) {
    // Why: a page gone to another site cannot be read, and holds nothing of the dashboard any more.
    console.warn('Dashboard not readable:', error);
    return false;
  }
}

function isDashboardKnown(opened = openedDashboard) {
  const record = opened?.frame && dashboardRecords.get(opened.frame);
  // Why: for one task after a page is left, the record is still that of the page before.
  return Boolean(record?.start && record.page === opened.frame.contentDocument);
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
  showMessageTarget();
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
 * Name what its reader had set in a dashboard and that could not be put back; '' for nothing
 */
function sayLacks({ lacks = [] }) {
  const names = [...new Set(lacks)];
  if (!names.length) return '';
  const more = names.length > 3 ? ` et ${names.length - 3} de plus` : '';
  return `${names.length > 1 ? 'Filtres non remis' : 'Filtre non remis'} : ${names.slice(0, 3).join(', ')}${more}`;
}

/**
 * Open a dashboard beside the conversation. Resolves to whether it is one the server knows.
 */
async function openDashboard(
  slug,
  { title = '', search = '', hash = '', state = null, view = 'conversation', known, aside } = {},
) {
  const opened = { slug, title, search, hash, state, aside, frame: null, busy: true };
  clearDashboardStage();
  openedDashboard = opened;
  putInAddress(slug, shownVariant());
  document.getElementById('dashboardTitle').textContent = title || 'Tableau de bord';
  document.getElementById('dashboardOwner').textContent = '';
  document.getElementById('dashboardOpen').href = dashboardBase(slug) + search;
  dashboardNote('Chargement…');
  keepParagraphInPlace(() => {
    placeDashboard(true);
    showDashboardView(view);
    showMessageTarget();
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

  const path = state?.path?.startsWith(dashboardBase(slug)) ? state.path : dashboardBase(slug);
  try {
    const { frame, still } = await loadDashboardFrame(
      path + (state?.search ?? search) + (state?.hash ?? hash),
      opened.title,
      followShownPage,
    );
    if (openedDashboard !== opened) return true;
    // Why: a page opened for the first time is shown at once; one that is put back as it was, once it is.
    if (state && [...state.set, ...state.pressed, ...state.turned, ...state.scroll].some(Boolean)) {
      await still;
      opened.lacks = await restoreDashboard(frame, state);
      if (openedDashboard !== opened) return true;
      scrollDashboard(frame, state.scroll);
    }
    opened.frame = frame;
    frame.inert = false;
    frame.classList.add('is-shown');
    dashboardNote(sayLacks(opened));
    followShownPage(frame);
    await still;
  } catch (error) {
    console.warn('Dashboard not opened:', error);
    if (openedDashboard === opened) dashboardNote('Le tableau de bord ne se charge pas.');
  }
  opened.busy = false;
  return true;
}

/**
 * Open again a dashboard that did not load
 */
function reopenDashboard({ slug, title, search, hash, state, aside }, known) {
  const view = document.getElementById('section-explorations').dataset.view;
  return openDashboard(slug, { title, search, hash, state, aside, view, known });
}

/**
 * Which variant of a multi-source dashboard is open, null for the others
 */
function shownVariant() {
  const { frame, state, search } = openedDashboard;
  return new URLSearchParams(frame ? frame.contentWindow.location.search : (state?.search ?? search)).get('q');
}

// Why: a dashboard may lead to its other variants itself, or to another dashboard, which is then the one open.
async function followShownPage(frame) {
  const opened = openedDashboard;
  if (opened?.frame !== frame) return;
  const { pathname, search, hash } = frame.contentWindow.location;
  const slug = pathname.match(DASHBOARD_PATH)?.[1];
  if (!slug || slug === opened.slug) return putInAddress(opened.slug, shownVariant());
  const view = document.getElementById('section-explorations').dataset.view;
  const { aside } = opened;
  if (!(await openDashboard(slug, { search, hash, view, aside }))) showError('Ce tableau de bord est introuvable.');
}

function clearDashboardStage() {
  document.getElementById('dashboardStage')?.replaceChildren();
  openedDashboard = null;
  panelMoves++;
  showMessageTarget();
}

function closeDashboard() {
  keepParagraphInPlace(() => {
    clearDashboardStage();
    placeDashboard(false);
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
  const known = lastState(opened);
  opened.state = known && toPutBack(known);
  try {
    const { slug, title, search, state, aside } = opened;
    sessionStorage.setItem(
      dashboardStorageKey(currentConversationId),
      JSON.stringify({ slug, title, search: state?.search ?? search, state, aside }),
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
  requestTargets = [];
  showMessageTarget();
  if (!openedDashboard) return;
  keepOpenedDashboard();
  clearDashboardStage();
  placeDashboard(false);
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
  if (e.target.closest('#chatTargetToggle')) {
    setDashboardAside(!openedDashboard.aside);
    return document.getElementById('chatInput').focus();
  }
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
  const slug = address.pathname.match(DASHBOARD_PATH)?.[1];
  if (!slug || address.origin !== window.location.origin || link.matches('.dashboard-card-full')) return;
  if (!document.getElementById('dashboardPanel')) {
    if (link.closest('.dashboard-card')) link.target = '_blank';
    return;
  }
  e.preventDefault();
  if (openedDashboard?.slug === slug) {
    const asks = [...address.searchParams.keys()].some((name) => name !== 'q') || address.hash;
    // Why: the line that says what the agent chose names no variant; the one open is of the same dashboard.
    const isShown = address.searchParams.get('q') === shownVariant() || link.matches('.event-dashboard_target a');
    if (!asks && isShown) {
      setDashboardAside(false);
      showDashboardView('dashboard');
      if (!openedDashboard.frame && !openedDashboard.busy) reopenDashboard(openedDashboard);
      return;
    }
  }
  if (isBeingWritten(openedDashboard)) return window.open(link.href, '_blank');
  const known = await servedDashboard(slug);
  if (!link.isConnected) return;
  if (!known?.missing) {
    return openDashboard(slug, { search: address.search, hash: address.hash, view: 'dashboard', known });
  }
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
  requestTargets = [];
  showMessageTarget();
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
  if (!opened.busy && !opened.frame) {
    const served = await servedDashboard(opened.slug);
    const mended = served?.files && JSON.stringify(served.files) !== opened.print;
    if (openedDashboard === opened && mended) await reopenDashboard(opened, served);
    return;
  }
  if (opened.busy || !isDashboardKnown(opened)) return lookAtDashboard();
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
    if (print !== opened.seen) Object.assign(opened, { seen: print, tries: 0, warned: false });
    if (await updateDashboard(opened, served)) {
      Object.assign(opened, { print, offered: false, asked: false, warned: false });
    } else if (openedDashboard === opened && opened.asked) {
      lookAtDashboard();
    } else if (openedDashboard === opened) {
      opened.offered = opened.warned || (isDashboardKnown(opened) && isHeldByReader(opened));
      opened.warned ||= opened.offered && !fieldBeingUsed(opened.frame) && wouldLose(opened);
      const resets = isDashboardKnown(opened) && dashboardRecords.get(opened.frame).wrote;
      const news = resets ? 'Nouvelle version, filtres remis à zéro' : 'Nouvelle version disponible';
      const said = opened.warned ? 'Vos changements non enregistrés seront perdus' : news;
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
  if (!inPlace(changedSheets()) && !opened.asked && (opened.warned || isHeldByReader(opened))) return false;
  dashboardNote('Mise à jour…');
  await refreshKeptFiles(askedFiles(opened, changed));
  if (openedDashboard !== opened) return false;
  const sheets = changedSheets();
  if (inPlace(sheets)) await swapStylesheets(sheets);
  else if (!(await swapFrames(opened))) return false;
  if (openedDashboard !== opened) return false;
  opened.files = served.files;
  dashboardNote(sayLacks(opened));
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
  // Why: what they were writing may be refused only now; they are told once, then their second click is their answer.
  if (openedDashboard === opened && opened.asked && isHeldByReader(opened) && !opened.warned && wouldLose(opened)) {
    Object.assign(opened, { asked: false, warned: true });
    return false;
  }
  const { pathname, search, hash } = old.contentWindow.location;
  const page = await fetch(pathname + search, { cache: 'reload' });
  if (!page.ok) throw new Error(`Dashboard page answered ${page.status}`);
  if (openedDashboard !== opened) return false;
  const { frame, still } = await loadDashboardFrame(pathname + search + hash, opened.title, followShownPage);
  try {
    await still;
    // Why: the reader may go on using the page shown meanwhile; what they set last is what the new one takes.
    let applied = null;
    let state = null;
    let lacks = [];
    for (let round = 0; round < 3 && openedDashboard === opened; round++) {
      state = toPutBack(changedInDashboard(opened));
      const set = JSON.stringify([state.set, state.pressed, state.turned]);
      if (set === applied) break;
      applied = set;
      lacks = await restoreDashboard(frame, state);
    }
    const stays = openedDashboard === opened && dashboardRecords.get(old) === record;
    if (stays && opened.asked && mayPersist(opened) && fieldBeingUsed(old)) opened.asked = false;
    if (!stays || (!opened.asked && isHeldByReader(opened))) {
      frame.remove();
      return false;
    }
    if (isBroken(frame, old)) {
      throw new BrokenDashboard(`Broken version: ${dashboardRecords.get(frame).errors.join(' ; ')}`);
    }
    // Why: the new version may have renamed or dropped the field of a text its reader has not saved.
    if (!opened.warned && dropsDraft(frame, state, mayPersist(opened))) {
      Object.assign(opened, { asked: false, warned: true });
      frame.remove();
      return false;
    }

    scrollDashboard(frame, readDashboard(old).scroll);
    const focused = document.activeElement === old ? old.contentDocument.activeElement : null;
    const key = focused && dashboardControls(old.contentDocument).find(({ control }) => control === focused)?.key;
    record.left = true;
    frame.inert = false;
    old.inert = true;
    old.classList.replace('is-shown', 'is-leaving');
    // Why: whoever asked for the new version all the same was told what it loses.
    Object.assign(opened, { frame, lacks: opened.warned ? [] : lacks });
    if (key) {
      const same = dashboardControls(frame.contentDocument).find((found) => found.key === key);
      same?.control.focus({ preventScroll: true });
    }
    frame.classList.add('is-shown');
    const fade = window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 0 : 180;
    followShownPage(frame);
    await frame.animate([{ opacity: 0 }, { opacity: 1 }], { duration: fade }).finished;
    old.remove();
    return true;
  } catch (error) {
    frame.remove();
    throw error;
  }
}
