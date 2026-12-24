/**
 * The left menu, folded into a rail while a dashboard is open beside the conversation (style.css, "Folded menu").
 * Loaded in the head, so that the page is first painted as it will stay.
 * Depends on: dashboard-panel.js (keepParagraphInPlace)
 */

const MENU_CHOICE = 'autometa-menu';
const pageRoot = document.documentElement;

function showMenuState() {
  const unfolded = pageRoot.classList.contains('menu-unfolded');
  const button = document.getElementById('menuFold');
  button?.setAttribute('aria-expanded', String(unfolded));
  button?.setAttribute('title', unfolded ? 'Replier le menu' : 'Déplier le menu');
}

pageRoot.classList.toggle('menu-unfolded', localStorage.getItem(MENU_CHOICE) === 'unfolded');

document.addEventListener('DOMContentLoaded', showMenuState);

document.addEventListener('click', (e) => {
  if (!e.target.closest('#menuFold')) return;
  keepParagraphInPlace(() => pageRoot.classList.toggle('menu-unfolded'));
  showMenuState();
  localStorage.setItem(MENU_CHOICE, pageRoot.classList.contains('menu-unfolded') ? 'unfolded' : 'folded');
});
