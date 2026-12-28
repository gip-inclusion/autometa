/**
 * Which dashboard is open beside the conversation, as the address says it.
 * Loaded in the head, so that the page is first painted with the dashboard's place.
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
