/**
 * Autometa Chat Interface
 * Init, uploads, auth, htmx event wiring.
 * Depends on: utils.js, actions.js, render.js, stream.js, dashboard-panel.js
 */

// File upload state
let pendingFiles = []; // Files waiting to be uploaded
const MAX_FILE_SIZE = 200 * 1024 * 1024; // 200 MB

// Scroll position management for htmx navigation
let isPopState = false;

/**
 * What a conversation page's path names: its conversation, and for a permalink a message and an element of it
 */
function parseConversationPath(path) {
  const match = path.match(/^\/c\/([^/]+)(?:\/(\d+)(?:\/([^/]+))?)?$/);
  if (!match || match[1] === 'new') return null;
  const [, conversation, message, anchor] = match;
  return { conversation, message, anchor };
}

// Save scroll position before htmx request
document.body.addEventListener('htmx:beforeRequest', (e) => {
  if (e.detail.target.id === 'main' && !isPopState) {
    const state = { scrollY: window.scrollY, ...history.state };
    history.replaceState(state, '');
  }
});

// Why: htmx émet htmx:afterSettle une fois par élément installé — le swap principal ET chaque
// bloc out-of-band (les récentes de la sidebar). e.detail.target vaut #main pour tous ; seul
// e.target désigne l'élément réellement remplacé.
function isMainSwap(e) {
  return e.target.id === 'main';
}

// htmx navigation handler
// Why: restored from the back-forward cache after creating a conversation, /c/new would keep its
// send in progress and the id of the conversation it created.
window.addEventListener('pageshow', (e) => {
  if (e.persisted && sending) window.location.reload();
});

// Why: htmx 2.0.4 kept its copies of pages in localStorage; later versions keep them in sessionStorage and leave
// the old ones there for good.
document.addEventListener('DOMContentLoaded', () => localStorage.removeItem('htmx-history-cache'));

// Why: the thread a stream writes in is about to leave the page; the next one opens its own once installed.
document.body.addEventListener('htmx:beforeSwap', (e) => {
  if (isMainSwap(e)) closeEventSource();
});

// Use afterSettle (not afterSwap) — URL is already pushed at this point.
document.body.addEventListener('htmx:afterSettle', (e) => {
  if (!isMainSwap(e)) return;

  const path = window.location.pathname;
  const convId = parseConversationPath(path)?.conversation ?? null;

  closeEventSource();
  releaseConversation();
  currentConversationId = convId;
  // Why: the composer is replaced by the swap, module state is not.
  turnState = 'idle';
  sending = false;
  clearPendingFiles();

  initChat();
  initKnowledge();

  if (convId) {
    installConversation(convId);
    // The activated recents link lives inside the OOB-swapped block and is destroyed on nav;
    // move focus to the main region so keyboard users don't fall back to the top of the page.
    if (!isPopState) document.getElementById('main')?.focus({ preventScroll: true });
  } else if (!isPopState) {
    window.scrollTo(0, 0);
    if (path === '/c/new') {
      document.getElementById('chatInput')?.focus();
    }
  }

  isPopState = false;
});

// Why: htmx swaps #main alone and keeps a copy of it, taken here. A dialog left open would leave its backdrop and the
// body's scroll lock over the next page, and come back open in the copy, without the Bootstrap instance that closes it.
document.body.addEventListener('htmx:beforeHistorySave', (e) => {
  for (const dialog of e.detail.historyElt.querySelectorAll('.modal.show, .offcanvas.show')) {
    (dialog.classList.contains('modal') ? bootstrap.Modal : bootstrap.Offcanvas).getInstance(dialog)?.hide();
    // Why: Bootstrap finishes closing on transitionend, which it dispatches itself once the animation time is up.
    dialog.dispatchEvent(new Event('transitionend'));
  }
  for (const backdrop of document.querySelectorAll('.modal-backdrop, .offcanvas-backdrop')) {
    backdrop.dispatchEvent(new Event('transitionend'));
  }
  for (const dialog of e.detail.historyElt.querySelectorAll('dialog[open]')) dialog.close();
});

// Why: on Back or Forward to a page it kept no copy of, htmx asks the server for it while the address already names the
// entry; what a conversation still being installed waits for belongs to the page being left.
document.body.addEventListener('htmx:historyCacheMiss', () => {
  releaseConversation();
});

// Restore scroll position on back/forward
window.addEventListener('popstate', (e) => {
  isPopState = true;
  if (e.state && typeof e.state.scrollY === 'number') {
    // Delay to let htmx finish swapping content
    setTimeout(() => {
      window.scrollTo(0, e.state.scrollY);
    }, 50);
  }
});

// =============================================================================
// Init functions
// =============================================================================

/**
 * Draw the charts of a knowledge file, which arrives rendered by the server
 */
function initKnowledge() {
  const markdownContent = document.getElementById('markdownContent');
  if (markdownContent) renderMermaid(markdownContent);
}

/**
 * Initialize the chat interface
 */
function initChat() {
  // Fork button and sidebar work on all conversation pages (including readonly)
  initForkButton();
  initActionsSidebar();
  initDashboardPanel();

  const input = document.getElementById('chatInput');
  const sendBtn = document.getElementById('chatSendBtn');
  const cancelBtn = document.getElementById('chatCancelBtn');

  if (!input || !sendBtn) return;

  // Skip on knowledge pages - they have their own chat handling
  if (document.getElementById('knowledgeContent')) return;

  // Why: Firefox restores a button's disabled state across reloads.
  renderComposer();

  // Check for conversation ID in URL (skip if already installed by inline script)
  const urlParams = new URLSearchParams(window.location.search);
  const convId = urlParams.get('conv');
  if (convId && !currentConversationId) {
    currentConversationId = convId;
    installConversation(convId);
  }

  // Auto-grow textarea
  input.addEventListener('input', () => autoGrow(input));

  // Send on button click
  sendBtn.addEventListener('click', () => sendMessage());

  // Before the Enter handler: picking a mention with Enter must not send the message
  initJobMentions(input);

  // Send on Enter (Shift+Enter for newline)
  input.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });

  // Cancel button
  if (cancelBtn) {
    cancelBtn.addEventListener('click', () => cancelStream());
  }

  // File upload handling
  initFileUpload();

  // Title editing
  initTitleEditing();
}

let jobNames = null;

// Why: the promise is cached, not its result — keystrokes during the first request must not start new ones
function loadJobNames() {
  jobNames ??= fetch('/api/jobs/pipelines/names')
    .then(async (resp) => (resp.ok ? (await resp.json()).names : []))
    .catch(() => []);
  return jobNames;
}

function mentionAtCaret(input) {
  const before = input.value.slice(0, input.selectionStart);
  const match = before.match(/(?:^|\s)@([\p{L}\p{N}_.-]*)$/u);
  return match ? { query: match[1], start: before.length - match[1].length } : null;
}

/**
 * `@` autocompletion. A job's name: the server joins its context to the message. A person, offered to the owner
 * only: the server makes them a member of the conversation when the message is sent.
 */
function initJobMentions(input) {
  const list = document.createElement('ul');
  list.className = 'job-mentions';
  list.id = 'jobMentions';
  list.setAttribute('role', 'listbox');
  list.hidden = true;
  input.closest('.chat-bar').appendChild(list);
  let active = 0;

  const close = () => {
    list.hidden = true;
    list.replaceChildren();
  };
  const highlight = () => {
    [...list.children].forEach((li, i) => {
      li.setAttribute('aria-selected', String(i === active));
    });
  };
  const pick = (name) => {
    const mention = mentionAtCaret(input);
    if (!mention) return;
    const after = input.value.slice(input.selectionStart);
    input.value = `${input.value.slice(0, mention.start)}${name} ${after}`;
    const caret = mention.start + name.length + 1;
    input.setSelectionRange(caret, caret);
    close();
    input.focus();
  };

  input.addEventListener('input', async () => {
    const mention = mentionAtCaret(input);
    if (!mention) return close();
    const query = mention.query.toLowerCase();
    const members = memberEmails();
    const [found, jobs] = await Promise.all([
      'mentionPeople' in input.dataset ? searchPeople(query) : [],
      loadJobNames(),
    ]);
    if (mentionAtCaret(input)?.query.toLowerCase() !== query) return;
    // Why: a word that names a job names the job; the server adds no one by it.
    const named = new Set(jobs.map((n) => n.toLowerCase()));
    const people = found
      .filter((p) => p.handle && !members.has(p.email) && !named.has(p.handle.toLowerCase()))
      .slice(0, 5);
    const names = jobs.filter((n) => n.toLowerCase().startsWith(query)).slice(0, 8);
    if (!people.length && !names.length) return close();
    active = 0;
    const options = [
      ...people.map((person) => {
        const li = personOption(person, `@${person.handle} · ${person.name}`);
        li.dataset.name = person.handle;
        return li;
      }),
      ...names.map((name) => {
        const li = document.createElement('li');
        li.setAttribute('role', 'option');
        li.dataset.name = name;
        li.textContent = `@${name}`;
        return li;
      }),
    ];
    for (const li of options) {
      li.addEventListener('mousedown', (e) => {
        e.preventDefault();
        pick(li.dataset.name);
      });
    }
    list.replaceChildren(...options);
    list.hidden = false;
    highlight();
  });

  input.addEventListener('keydown', (e) => {
    if (list.hidden) return;
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      active = (active + (e.key === 'ArrowDown' ? 1 : -1) + list.children.length) % list.children.length;
      highlight();
    } else if (e.key === 'Enter' || e.key === 'Tab') {
      e.preventDefault();
      e.stopImmediatePropagation();
      pick(list.children[active].dataset.name);
    } else if (e.key === 'Escape') {
      close();
    }
  });
  input.addEventListener('blur', close);
}

/**
 * Initialize actions sidebar toggle and interactions
 */
function initActionsSidebar() {
  const sidebarToggle = document.getElementById('sidebarToggle');
  const chatWithSidebar = document.getElementById('chatWithSidebar');

  if (sidebarToggle && chatWithSidebar) {
    // Remove existing listener to prevent duplicates
    sidebarToggle.replaceWith(sidebarToggle.cloneNode(true));
    const newToggle = document.getElementById('sidebarToggle');

    newToggle.addEventListener('click', () => {
      chatWithSidebar.classList.toggle('sidebar-collapsed');
    });
  }

  // Initialize tab toggle (TOC / Actions)
  initSidebarTabToggle();

  // Initialize filter toggle (data/detailed)
  initActionsFilterToggle();
}

/**
 * Initialize fork button functionality
 */
function initForkButton() {
  const forkBtn = document.getElementById('forkConvBtn');
  if (!forkBtn) return;

  // Remove existing listener to prevent duplicates
  forkBtn.replaceWith(forkBtn.cloneNode(true));
  const newForkBtn = document.getElementById('forkConvBtn');

  newForkBtn.addEventListener('click', async () => {
    if (!currentConversationId) return;

    newForkBtn.disabled = true;
    newForkBtn.innerHTML = '<i class="ri-loader-4-line ri-spin"></i>';

    try {
      if (!isValidConversationId(currentConversationId)) return;
      const resp = await fetch(`/api/conversations/${currentConversationId}/fork`, { method: 'POST' });
      if (resp.ok) {
        const data = await resp.json();
        window.location.href = data.links.view;
      } else {
        const err = await resp.json();
        alert(`Erreur: ${err.error || 'Impossible de dupliquer'}`);
        newForkBtn.disabled = false;
        newForkBtn.innerHTML = '<i class="ri-git-branch-line"></i> <span>Dupliquer</span>';
      }
    } catch (e) {
      alert('Erreur réseau');
      newForkBtn.disabled = false;
      newForkBtn.innerHTML = '<i class="ri-git-branch-line"></i> <span>Dupliquer</span>';
    }
  });
}

/**
 * Initialize title editing functionality
 */
function initTitleEditing() {
  const editBtn = document.getElementById('editTitleBtn');
  const autoBtn = document.getElementById('autoTitleBtn');
  const titleDisplay = document.getElementById('convTitleDisplay');
  const titleEdit = document.getElementById('convTitleEdit');
  const titleInput = document.getElementById('convTitleInput');
  const saveBtn = document.getElementById('saveTitleBtn');
  const cancelBtn = document.getElementById('cancelTitleBtn');

  if (!editBtn || !titleDisplay || !titleEdit) return;

  // Show edit form
  editBtn.addEventListener('click', () => {
    titleDisplay.classList.add('d-none');
    titleEdit.classList.remove('d-none');
    editBtn.classList.add('d-none');
    if (autoBtn) autoBtn.classList.remove('d-none');
    titleInput.focus();
    titleInput.select();
  });

  // Cancel editing
  cancelBtn.addEventListener('click', () => {
    titleEdit.classList.add('d-none');
    titleDisplay.classList.remove('d-none');
    editBtn.classList.remove('d-none');
    if (autoBtn) autoBtn.classList.add('d-none');
  });

  // Save title
  saveBtn.addEventListener('click', () => saveTitle());
  titleInput.addEventListener('keydown', (e) => {
    if (e.key === 'Enter') {
      e.preventDefault();
      saveTitle();
    } else if (e.key === 'Escape') {
      cancelBtn.click();
    }
  });

  async function saveTitle() {
    const newTitle = titleInput.value.trim();
    if (!newTitle || !currentConversationId) return;

    try {
      if (!isValidConversationId(currentConversationId)) return;
      const response = await fetch(`/api/conversations/${currentConversationId}`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ title: newTitle }),
      });

      if (response.ok) {
        // Update displayed title
        const h1 = titleDisplay.querySelector('h1');
        if (h1) h1.textContent = newTitle;
        titleEdit.classList.add('d-none');
        titleDisplay.classList.remove('d-none');
        editBtn.classList.remove('d-none');
        if (autoBtn) autoBtn.classList.add('d-none');
      }
    } catch (error) {
      console.error('Failed to save title:', error);
    }
  }

  // Auto-generate title
  if (autoBtn) {
    autoBtn.addEventListener('click', async () => {
      if (!currentConversationId) return;

      autoBtn.disabled = true;
      autoBtn.innerHTML = '<i class="ri-loader-4-line ri-spin"></i>';

      try {
        if (!isValidConversationId(currentConversationId)) return;
        const response = await fetch(`/api/conversations/${currentConversationId}/generate-title`, {
          method: 'POST',
        });

        if (response.ok) {
          const data = await response.json();
          const h1 = titleDisplay.querySelector('h1');
          if (h1) h1.textContent = data.title;
          titleInput.value = data.title;
        }
      } catch (error) {
        console.error('Failed to generate title:', error);
      } finally {
        autoBtn.disabled = false;
        autoBtn.innerHTML = '<i class="ri-magic-line"></i>';
      }
    });
  }
}

// =============================================================================
// File upload
// =============================================================================

/**
 * Initialize file upload functionality
 */
function initFileUpload() {
  const uploadBtn = document.getElementById('chatUploadBtn');
  const fileInput = document.getElementById('chatFileInput');

  if (!uploadBtn || !fileInput) return;

  // Remove existing listeners by cloning
  uploadBtn.replaceWith(uploadBtn.cloneNode(true));
  const newUploadBtn = document.getElementById('chatUploadBtn');

  // Click upload button to trigger file input
  newUploadBtn.addEventListener('click', () => {
    fileInput.click();
  });

  // Handle file selection
  fileInput.addEventListener('change', (e) => {
    const files = Array.from(e.target.files);
    addPendingFiles(files);
    fileInput.value = ''; // Reset so same file can be selected again
  });

  // Allow drag and drop on the chat input area
  const chatBar = document.querySelector('.chat-bar');
  if (chatBar) {
    chatBar.addEventListener('dragover', (e) => {
      e.preventDefault();
      chatBar.classList.add('drag-over');
    });

    chatBar.addEventListener('dragleave', (e) => {
      e.preventDefault();
      chatBar.classList.remove('drag-over');
    });

    chatBar.addEventListener('drop', (e) => {
      e.preventDefault();
      chatBar.classList.remove('drag-over');
      const files = Array.from(e.dataTransfer.files);
      addPendingFiles(files);
    });
  }
}

/**
 * Add files to the pending upload queue
 */
function addPendingFiles(files) {
  // Why: a message sent during a turn waits with its text only — a file dropped now would leave with the next one.
  if (turnState !== 'idle') return showError('Attendez la fin de la réponse pour joindre un fichier.');
  for (const file of files) {
    // Check file size
    if (file.size > MAX_FILE_SIZE) {
      showError(`Fichier trop volumineux: ${file.name} (max 200 Mo)`);
      continue;
    }

    // Check for duplicates
    if (pendingFiles.some((f) => f.name === file.name && f.size === file.size)) {
      continue;
    }

    pendingFiles.push(file);
  }

  updatePendingFilesUI();
}

/**
 * Remove a file from the pending queue
 */
function removePendingFile(index) {
  pendingFiles.splice(index, 1);
  updatePendingFilesUI();
}

/**
 * Update the UI to show pending files
 */
function updatePendingFilesUI() {
  const container = document.getElementById('chatPendingFiles');
  const input = document.getElementById('chatInput');
  if (!container) return;

  if (pendingFiles.length === 0) {
    container.innerHTML = '';
    return;
  }

  container.innerHTML = pendingFiles
    .map(
      (file, index) => `
    <div class="pending-file" data-index="${index}">
      <i class="ri-file-line"></i>
      <span class="pending-file-name" title="${escapeHtml(file.name)}">${escapeHtml(file.name)}</span>
      <span class="pending-file-size">(${formatFileSize(file.size)})</span>
      <button type="button" class="pending-file-remove" onclick="removePendingFile(${index})" title="Supprimer">
        <i class="ri-close-line"></i>
      </button>
    </div>
  `,
    )
    .join('');
}

/**
 * Upload pending files to a conversation
 * Returns array of context messages for the uploaded files
 */
async function uploadPendingFiles(convId) {
  if (!isValidConversationId(convId)) return [];

  const files = pendingFiles;
  pendingFiles = [];
  const contextMessages = [];

  for (const file of files) {
    const formData = new FormData();
    formData.append('file', file);

    try {
      const response = await fetch(`/api/conversations/${convId}/files`, { method: 'POST', body: formData });
      const data = await response.json();
      if (response.ok) {
        contextMessages.push(data.context_message);
      } else {
        showError(`Erreur upload ${file.name}: ${data.error || 'Échec'}`);
      }
    } catch (error) {
      console.error(`Failed to upload ${file.name}:`, error);
      showError(`Erreur upload ${file.name}`);
    }
  }

  updatePendingFilesUI();

  return contextMessages;
}

/**
 * Clear pending files (used when navigating away)
 */
function clearPendingFiles() {
  pendingFiles = [];
  updatePendingFilesUI();
}

// =============================================================================
// Auth Status (banner only — no interactive auth flow)
// =============================================================================

let isAuthenticated = false;

/**
 * Check authentication status on page load.
 * Shows a warning banner when CLI backend has no credentials configured.
 */
async function checkAuthStatus() {
  try {
    const resp = await fetch('/api/auth/status');
    const data = await resp.json();
    isAuthenticated = data.authenticated;

    const banner = document.getElementById('authBanner');
    if (banner) {
      const showBanner = data.auth_required && !data.authenticated;
      banner.classList.toggle('d-none', !showBanner);
    }

    return isAuthenticated;
  } catch (e) {
    console.error('Failed to check auth status:', e);
    return false;
  }
}

// Check auth status on page load
document.addEventListener('DOMContentLoaded', checkAuthStatus);
document.addEventListener('DOMContentLoaded', () => setInterval(watchWhileIdle, 5000));
// Also check after htmx navigations
document.body.addEventListener('htmx:afterSettle', (e) => {
  if (isMainSwap(e)) checkAuthStatus();
});

// Why: handlers attached here so they survive htmx swaps —
// explorations.html {% block scripts %} sits inside #main and isn't re-run.

async function relaunchConversation() {
  if (!currentConversationId) return;
  const btn = document.getElementById('relaunchBtn');
  if (btn) {
    btn.disabled = true;
    btn.innerHTML = '<i class="ri-loader-4-line ri-spin"></i> Relance...';
  }
  try {
    const resp = await fetch(`/api/conversations/${currentConversationId}/relaunch`, { method: 'POST' });
    const data = await resp.json();
    if (resp.ok) {
      startStream();
    } else {
      alert(data.error || 'Erreur');
      if (btn) {
        btn.disabled = false;
        btn.innerHTML = '<i class="ri-restart-line"></i> Relancer';
      }
    }
  } catch (e) {
    alert('Erreur réseau');
    if (btn) {
      btn.disabled = false;
      btn.innerHTML = '<i class="ri-restart-line"></i> Relancer';
    }
  }
}

async function decideMemory(button) {
  const card = button.closest('.memory-card');
  const buttons = card.querySelectorAll('button');
  for (const each of buttons) each.disabled = true;
  let failure = 'Erreur réseau, réessayez.';
  try {
    const res = await fetch(button.dataset.memoryDecision, { method: 'POST' });
    const answer = await res.text();
    if (res.ok) {
      card.outerHTML = answer;
      return;
    }
    failure = [403, 404, 503].includes(res.status) ? answer : 'La décision n’a pas été enregistrée, réessayez.';
  } catch (e) {
    console.error('Memory decision not sent:', e);
  }
  for (const each of buttons) each.disabled = false;
  const said = card.querySelector('[role="alert"]') || card.appendChild(document.createElement('p'));
  said.setAttribute('role', 'alert');
  said.textContent = failure;
}

async function pinConversation() {
  if (!currentConversationId) return;
  const currentTitle = document.querySelector('.conv-title-display h1')?.textContent?.trim() || '';
  const label = prompt('Label pour la sidebar :', currentTitle);
  if (label === null) return;
  const res = await fetch(`/api/conversations/${currentConversationId}/pin`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ label }),
  });
  if (res.ok) window.location.reload();
}

async function unpinConversation() {
  if (!currentConversationId) return;
  const res = await fetch(`/api/conversations/${currentConversationId}/pin`, { method: 'DELETE' });
  if (res.ok) window.location.reload();
}

function openFlagDialog(btn) {
  const dialog = document.getElementById('flagDialog');
  const textarea = document.getElementById('flagReason');
  const counter = document.getElementById('flagCounter');
  const removeBtn = document.getElementById('flagRemove');
  if (!dialog || !textarea) return;
  textarea.value = btn.dataset.currentReason || '';
  counter.textContent = String(textarea.value.length);
  if (removeBtn) removeBtn.hidden = !btn.dataset.canRemove;
  dialog.showModal();
  textarea.focus();
}

function closeFlagDialog() {
  document.getElementById('flagDialog')?.close();
}

function updateFlagCounter(input) {
  const counter = document.getElementById('flagCounter');
  if (counter) counter.textContent = String(input.value.length);
}

// Why: the menu opens in the top layer, out of the header's flow, so it is placed under its button here.
document.addEventListener(
  'beforetoggle',
  (e) => {
    if (e.target.id !== 'convMenu' || e.newState !== 'open') return;
    const button = document.querySelector('[popovertarget="convMenu"]').getBoundingClientRect();
    e.target.style.setProperty('--menu-top', `${button.bottom + 4}px`);
  },
  true,
);

document.body.addEventListener('click', (e) => {
  const menu = e.target.closest('#convMenu');
  if (menu?.hidePopover && menu.matches(':popover-open') && e.target.closest('button, a')) menu.hidePopover();

  const flagBtn = e.target.closest('#chatFlagBtn');
  if (flagBtn) return openFlagDialog(flagBtn);
  if (e.target.closest('#convMenuFlagBtn')) return openFlagDialog(document.getElementById('chatFlagBtn'));
  if (e.target.closest('#flagCancel')) return closeFlagDialog();
  if (e.target.closest('#pinConvBtn')) return pinConversation();
  if (e.target.closest('#unpinConvBtn')) return unpinConversation();
  const decision = e.target.closest('[data-memory-decision]');
  if (decision) return decideMemory(decision);
  if (e.target.closest('#relaunchBtn')) return relaunchConversation();
  const option = e.target.closest('.options-buttons button');
  if (option) return appendToComposer(option.dataset.prompt);
  const queued = e.target.closest('.event-queued');
  if (queued && !e.target.closest('a')) return takeQueued(queued, !e.target.closest('.queued-remove'));
});

document.body.addEventListener('keydown', (e) => {
  if (!e.target.matches('.event-queued') || (e.key !== 'Enter' && e.key !== ' ')) return;
  e.preventDefault();
  takeQueued(e.target, true);
});

document.body.addEventListener('input', (e) => {
  if (e.target.id === 'flagReason') updateFlagCounter(e.target);
});
