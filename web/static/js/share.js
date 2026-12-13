/**
 * Sharing a conversation: the panel under the share button, the people field, and members added by a mention.
 * The server renders the button and its panel (`_share.html`) and sends them again after each change.
 */

async function searchPeople(query) {
  if (!query) return [];
  try {
    const resp = await fetch(`/api/users?q=${encodeURIComponent(query)}`);
    return resp.ok ? (await resp.json()).users : [];
  } catch {
    return [];
  }
}

function memberEmails() {
  return new Set([...document.querySelectorAll('#convShareMembers [data-member]')].map((li) => li.dataset.member));
}

function personOption(person, label) {
  const li = document.createElement('li');
  li.setAttribute('role', 'option');
  li.className = 'person';
  li.dataset.email = person.email;
  const name = document.createElement('span');
  name.textContent = label;
  const email = document.createElement('small');
  email.textContent = person.email;
  li.append(name, email);
  return li;
}

function shareRequest(method, url, values) {
  return htmx.ajax(method, url, { target: '#convShare', swap: 'outerHTML', values });
}

function refreshShare() {
  if (currentConversationId && document.getElementById('convShare')) {
    shareRequest('GET', `/api/conversations/${currentConversationId}/sharing`);
  }
}

function closePeople() {
  const list = document.getElementById('convSharePeople');
  if (!list) return;
  list.hidden = true;
  list.replaceChildren();
  document.getElementById('convShareAdd')?.setAttribute('aria-expanded', 'false');
}

async function listPeople(input) {
  const list = document.getElementById('convSharePeople');
  const query = input.value.trim();
  const members = memberEmails();
  const people = (await searchPeople(query)).filter((p) => !members.has(p.email)).slice(0, 8);
  if (input.value.trim() !== query) return;
  if (!people.length) return closePeople();
  list.replaceChildren(...people.map((p) => personOption(p, p.name)));
  list.firstChild.setAttribute('aria-selected', 'true');
  list.hidden = false;
  input.setAttribute('aria-expanded', 'true');
}

function addMember(input, email) {
  closePeople();
  input.value = '';
  shareRequest('POST', input.dataset.addUrl, { email });
}

/**
 * Says under the conversation who a mention just made a member, with a way back
 */
function showAddedMembers(added) {
  const notice = document.getElementById('shareNotice');
  if (!notice || !added?.length) return;
  notice.replaceChildren(
    ...added.map((person) => {
      const line = document.createElement('span');
      line.textContent = `${person.name} a rejoint la conversation. `;
      const undo = document.createElement('button');
      undo.type = 'button';
      undo.className = 'btn btn-sm btn-link share-notice-undo';
      undo.dataset.email = person.email;
      undo.textContent = 'Annuler';
      line.append(undo);
      return line;
    }),
  );
  notice.hidden = false;
  refreshShare();
}

// Why: the panel opens in the top layer, out of the header's flow, so it is placed under its button here.
document.addEventListener(
  'beforetoggle',
  (e) => {
    if (e.target.id !== 'convSharePanel' || e.newState !== 'open') return;
    const button = document.getElementById('convShareBtn').getBoundingClientRect();
    e.target.style.setProperty('--share-top', `${button.bottom + 4}px`);
    e.target.style.setProperty('--share-right', `${Math.max(window.innerWidth - button.right, 8)}px`);
  },
  true,
);

// Why: each change swaps the button and its panel for the server's new ones; an open panel must stay open, and the
// field someone is adding people from must keep the focus.
let sharePanelOpen = false;
let shareFieldFocused = false;
document.body.addEventListener('htmx:beforeSwap', (e) => {
  if (e.detail.target?.id !== 'convShare') return;
  sharePanelOpen = Boolean(document.getElementById('convSharePanel')?.matches(':popover-open'));
  shareFieldFocused = document.activeElement?.id === 'convShareAdd';
});
document.body.addEventListener('htmx:afterSwap', (e) => {
  if (e.detail.target?.id !== 'convShare') return;
  // Why: a member added or removed leaves a line in the thread; a page at rest asks for it, a running turn brings it.
  if (turnState === 'idle') startStream({ quiet: true });
  if (!sharePanelOpen) return;
  document.getElementById('convSharePanel')?.showPopover();
  if (shareFieldFocused) document.getElementById('convShareAdd')?.focus();
});

// Why: the access request sent to an owner links to her panel, open.
if (window.location.hash === '#partage') document.getElementById('convSharePanel')?.showPopover();

document.body.addEventListener('input', (e) => {
  if (e.target.id === 'convShareAdd') listPeople(e.target);
});

document.body.addEventListener('keydown', (e) => {
  if (e.target.id !== 'convShareAdd') return;
  const options = [...document.querySelectorAll('#convSharePeople li')];
  const active = options.findIndex((li) => li.getAttribute('aria-selected') === 'true');
  if (!options.length) return;
  if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
    e.preventDefault();
    const next = (active + (e.key === 'ArrowDown' ? 1 : -1) + options.length) % options.length;
    options.forEach((li, i) => {
      li.setAttribute('aria-selected', String(i === next));
    });
  } else if (e.key === 'Enter') {
    e.preventDefault();
    addMember(e.target, options[Math.max(active, 0)].dataset.email);
  } else if (e.key === 'Escape') {
    // Why: Escape closes the list of people first; the panel itself closes on the next one.
    e.preventDefault();
    closePeople();
  }
});

document.body.addEventListener('mousedown', (e) => {
  const option = e.target.closest('#convSharePeople li');
  if (!option) return;
  e.preventDefault();
  addMember(document.getElementById('convShareAdd'), option.dataset.email);
});

document.body.addEventListener('click', async (e) => {
  const link = e.target.closest('#convShareLink');
  if (link) {
    await navigator.clipboard.writeText(new URL(link.dataset.link, window.location.origin).href);
    link.querySelector('span').textContent = 'Lien copié';
    return;
  }
  const undo = e.target.closest('.share-notice-undo');
  if (undo && currentConversationId) {
    shareRequest(
      'DELETE',
      `/api/conversations/${currentConversationId}/members/${encodeURIComponent(undo.dataset.email)}`,
    );
    undo.parentElement.remove();
    const notice = document.getElementById('shareNotice');
    notice.hidden = !notice.children.length;
  }
  if (e.target.closest('#forkFromNotice')) document.getElementById('forkConvBtn')?.click();
});
