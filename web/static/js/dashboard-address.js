/**
 * Which dashboard is open beside the conversation, as the address says it.
 * Loaded in the head, so that the page is first painted with the dashboard's place, and the menu folded beside it.
 * Depends on: menu.js (showMenuAsChosen)
 */

/**
 * What the address says is open beside the conversation: `?tdb=`, and `&q=` for a variant; '' when nothing is
 */
function dashboardInAddress() {
  const asked = new URLSearchParams(window.location.search);
  if (!window.location.pathname.startsWith('/c/') || !/^[a-z0-9_-]+$/.test(asked.get('tdb') ?? '')) return '';
  const variant = asked.get('q');
  return `?${new URLSearchParams({ tdb: asked.get('tdb'), ...(variant && { q: variant }) })}`;
}

/**
 * Give a dashboard its place beside the conversation, or take it back; without `open`, as the address says
 */
function placeDashboard(open = dashboardInAddress() !== '') {
  document.documentElement.classList.toggle('with-dashboard', open);
  showMenuAsChosen();
}

placeDashboard();
