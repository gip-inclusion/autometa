/**
 * The left menu, which folds into a rail (style.css, "Folded menu"): as the person last left it, unfolded at first,
 * and folded at first beside a dashboard, where each has its own choice.
 * Loaded in the head, so that the page is first painted as it will stay.
 */

const pageRoot = document.documentElement;

function menuSituation() {
  return pageRoot.classList.contains('with-dashboard')
    ? { choice: 'autometa-menu-beside-dashboard', first: 'folded' }
    : { choice: 'autometa-menu', first: 'unfolded' };
}

function showMenuState() {
  const folded = pageRoot.classList.contains('menu-folded');
  const button = document.getElementById('menuFold');
  button?.setAttribute('aria-expanded', String(!folded));
  button?.setAttribute('title', folded ? 'Déplier le menu' : 'Replier le menu');
}

/**
 * Fold or unfold the menu as chosen where the page now is: alone, or beside a dashboard
 */
function showMenuAsChosen() {
  const { choice, first } = menuSituation();
  pageRoot.classList.toggle('menu-folded', (localStorage.getItem(choice) ?? first) === 'folded');
  showMenuState();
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

// Why: a page the browser kept whole and brings back may be older than the last choice.
window.addEventListener('pageshow', (e) => {
  if (e.persisted) showMenuAsChosen();
});

document.addEventListener('click', (e) => {
  if (!e.target.closest('#menuFold')) return;
  keepParagraphInPlace(() => pageRoot.classList.toggle('menu-folded'));
  showMenuState();
  localStorage.setItem(menuSituation().choice, pageRoot.classList.contains('menu-folded') ? 'folded' : 'unfolded');
});
