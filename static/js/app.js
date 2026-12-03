let publications = [];
let allWorkflows = [];
let currentPage = 1;
const workflowsPerPage = 20;
const refreshInterval = 30000; // 30 seconds

const LOG_CATEGORIES = ['general', 'supervisor', 'scheduler', 'downloader', 'ocr_processor', 'telegram_uploader'];
const LOG_CATEGORY_LABELS = {
    general: 'General',
    supervisor: 'Supervisor',
    scheduler: 'Scheduler',
    downloader: 'Downloader',
    ocr_processor: 'OCRProcessor',
    telegram_uploader: 'TelegramUploader',
};
let logStreams = {};
let logCollapsed = new Set();
const logBuffers = {}; // category -> array of lines (in arrival order)
const LOG_BUFFER_MAX = 2000;

// UI Management
function toggleSidebar(show) {
    const sidebar = document.getElementById('sidebar');
    const overlay = document.getElementById('sidebar-overlay');
    if (show) {
        sidebar.classList.remove('-translate-x-full');
        overlay.classList.remove('hidden');
    } else {
        sidebar.classList.add('-translate-x-full');
        overlay.classList.add('hidden');
    }
}

function showSection(sectionId) {
    // Update navigation
    const navItems = ['workflows', 'publications', 'logs', 'settings'];
    navItems.forEach(item => {
        const btn = document.getElementById(`nav-${item}`);
        if (!btn) return;
        if (item === sectionId) {
            btn.classList.add('bg-blue-600', 'text-white');
            btn.classList.remove('text-slate-400', 'hover:bg-slate-800', 'hover:text-white');
        } else {
            btn.classList.remove('bg-blue-600', 'text-white');
            btn.classList.add('text-slate-400', 'hover:bg-slate-800', 'hover:text-white');
        }
    });

    // Stop log streams when leaving the logs section
    if (sectionId !== 'logs') {
        stopLogStreams();
    }

    // Update sections
    document.getElementById('section-workflows').classList.add('hidden');
    document.getElementById('section-publications').classList.add('hidden');
    document.getElementById('section-logs').classList.add('hidden');
    document.getElementById('section-settings').classList.add('hidden');
    document.getElementById(`section-${sectionId}`).classList.remove('hidden');

    // Update title
    const titles = { workflows: 'Workflows', publications: 'Publications', logs: 'Logs', settings: 'Settings' };
    document.getElementById('section-title').textContent = titles[sectionId] || sectionId.charAt(0).toUpperCase() + sectionId.slice(1);

    if (sectionId === 'workflows') loadWorkflow(currentPage, document.getElementById('workflowSearch').value);
    if (sectionId === 'publications') loadPublications();
    if (sectionId === 'logs') loadLogs();
    if (sectionId === 'settings') loadSettings();

    // Close sidebar on mobile
    if (window.innerWidth < 1024) toggleSidebar(false);
}

function refreshCurrentSection() {
    const isWorkflows = !document.getElementById('section-workflows').classList.contains('hidden');
    const isSettings = !document.getElementById('section-settings').classList.contains('hidden');
    if (isWorkflows) loadWorkflow(currentPage, document.getElementById('workflowSearch').value);
    else if (isSettings) loadSettings();
    else loadPublications();

    checkHealth();
    loadThreads();
}

// Modal Management
function openModal(modalId) {
    const modal = document.getElementById(modalId);
    modal.classList.remove('opacity-0', 'pointer-events-none');
    document.body.classList.add('modal-active');

    if (modalId === 'modal-manual-download') {
        const container = document.getElementById('manualDatesContainer');
        if (container.children.length === 0) {
            addDateInput();
        }
    }
}

function closeModal(modalId) {
    const modal = document.getElementById(modalId);
    modal.classList.add('opacity-0', 'pointer-events-none');
    document.body.classList.remove('modal-active');
}

function showAlert(message, title = 'Notification') {
    return new Promise(resolve => {
        document.getElementById('dialog-title').textContent = title;
        document.getElementById('dialog-message').textContent = message;
        document.getElementById('dialog-cancel').classList.add('hidden');
        document.getElementById('dialog-ok').textContent = 'OK';

        const okBtn = document.getElementById('dialog-ok');
        const newOkBtn = okBtn.cloneNode(true);
        okBtn.parentNode.replaceChild(newOkBtn, okBtn);

        newOkBtn.onclick = () => {
            closeModal('modal-dialog');
            resolve();
        };

        openModal('modal-dialog');
    });
}

function showConfirm(message, title = 'Confirm') {
    return new Promise(resolve => {
        document.getElementById('dialog-title').textContent = title;
        document.getElementById('dialog-message').textContent = message;
        document.getElementById('dialog-cancel').classList.remove('hidden');
        document.getElementById('dialog-ok').textContent = 'Confirm';

        const okBtn = document.getElementById('dialog-ok');
        const cancelBtn = document.getElementById('dialog-cancel');

        const newOkBtn = okBtn.cloneNode(true);
        okBtn.parentNode.replaceChild(newOkBtn, okBtn);

        const newCancelBtn = cancelBtn.cloneNode(true);
        cancelBtn.parentNode.replaceChild(newCancelBtn, cancelBtn);

        newOkBtn.onclick = () => {
            closeModal('modal-dialog');
            resolve(true);
        };

        newCancelBtn.onclick = () => {
            closeModal('modal-dialog');
            resolve(false);
        };

        openModal('modal-dialog');
    });
}

// API Calls
async function checkHealth() {
    try {
        const response = await fetch('/api/health');
        const data = await response.json();

        const online = data.status === 'ok';
        const serverTime = new Date(data.timestamp);
        const serverTimeStr = serverTime.getHours().toString().padStart(2, '0') + ':' + serverTime.getMinutes().toString().padStart(2, '0');

        const indicator = document.getElementById('server-status-indicator');
        indicator.className = 'h-2 w-2 rounded-full mr-1.5 ' + (online ? 'bg-green-500 shadow-[0_0_8px_rgba(34,197,94,0.6)]' : 'bg-red-500');
        
        const nextSecs = Math.max(0, Math.floor(Number(data.next_check_in_seconds) || 0));
        const fmtNext = (secs) => {
            const h = Math.floor(secs / 3600);
            const m = Math.floor((secs % 3600) / 60);
            if (h > 0 && m > 0) return `${h}h ${m}m`;
            if (h > 0) return `${h}h`;
            if (m > 0) return `${m}m`;
            return '<1m';
        };

        const nextText = nextSecs ? `Next check in ${fmtNext(nextSecs)}` : '';
        document.getElementById('server-status-text').textContent = online ? `Online (${serverTimeStr})` : 'Offline';
        document.getElementById('next-check-text').textContent = nextText;
    } catch (error) {
        document.getElementById('server-status-indicator').className = 'h-2 w-2 rounded-full bg-red-500 mr-1.5';
        document.getElementById('server-status-text').textContent = 'Offline';
    }
}

async function loadThreads() {
    try {
        const response = await fetch('/api/threads');
        const threads = await response.json();

        const threadList = document.getElementById('thread-list');
        threadList.innerHTML = '';

        threads.forEach(t => {
            const item = document.createElement('div');
            item.className = 'flex flex-col';

            let statusColor = 'bg-slate-600';
            let statusText = 'Stopped';
            let pulseClass = '';
            const isStopped = !t.is_alive;

            if (t.is_alive) {
                if (t.status === 'running') {
                    statusColor = 'bg-green-500 shadow-[0_0_8px_rgba(34,197,94,0.4)]';
                    statusText = 'Running';
                    pulseClass = 'animate-pulse';
                } else {
                    statusColor = 'bg-blue-500';
                    statusText = 'Waiting';
                }
            }

            const displayName = t.name.replace('Thread', '');
            const isSupervisor = t.name === 'Supervisor';

            const statusEl = (isStopped && !isSupervisor)
                ? `<button onclick="startThread('${t.name}')" title="Click to restart" class="text-[10px] text-red-500 font-medium uppercase tracking-tight hover:text-red-400 hover:underline cursor-pointer">${statusText}</button>`
                : `<span class="text-[10px] text-slate-500 font-medium uppercase tracking-tight">${statusText}</span>`;

            item.innerHTML = `
                <div class="flex items-center justify-between">
                    <span class="text-xs font-medium text-slate-300">${displayName}</span>
                    <div class="flex items-center">
                        <span class="h-1.5 w-1.5 rounded-full ${statusColor} ${pulseClass} mr-2"></span>
                        ${statusEl}
                    </div>
                </div>
            `;
            threadList.appendChild(item);
        });
    } catch (error) {
        console.error('Error loading threads:', error);
    }
}

async function startThread(name) {
    try {
        await fetch(`/api/threads/${encodeURIComponent(name)}/start`, { method: 'POST' });
        loadThreads();
    } catch (error) {
        console.error('Error starting thread:', error);
    }
}

async function forceCheck() {
    if (!await showConfirm('Are you sure you want to check for new issues right now?')) return;
    try {
        const response = await fetch('/api/check', { method: 'POST' });
        if (!response.ok) throw new Error(`HTTP error! status: ${response.status}`);
        const data = await response.json();
        const count = Array.isArray(data) ? data.length : 0;
        await showAlert(count === 0 ? 'No new issues found.' : `Found ${count} new issues. Refreshing...`);
        loadWorkflow(1);
    } catch (error) {
        await showAlert('Error checking for new issues.');
    }
}

async function loadPublications() {
    try {
        const response = await fetch('/api/publications');
        publications = await response.json();
        publications.sort((a, b) => getPublicationDisplayName(a).localeCompare(getPublicationDisplayName(b)));
        
        const list = document.getElementById('publicationsList');
        const select = document.getElementById('manualPub');
        
        list.innerHTML = '';
        select.innerHTML = '<option value="">Select publication...</option>';
        
        publications.forEach(pub => {
            const displayName = getPublicationDisplayName(pub);
            const card = document.createElement('div');
            card.className = `bg-slate-900 border ${pub.enabled ? 'border-slate-800' : 'border-red-900/30 opacity-75'} rounded-xl p-5 hover:border-slate-700 transition-colors`;
            card.innerHTML = `
                <div class="flex justify-between items-start mb-4">
                    <div>
                        <h3 class="text-lg font-bold text-white">${displayName}</h3>
                        <p class="text-xs text-slate-500 font-mono">${pub.name}</p>
                    </div>
                    <label class="relative inline-flex items-center cursor-pointer">
                        <input type="checkbox" class="sr-only peer" ${pub.enabled ? 'checked' : ''} onchange="togglePublication('${pub.name}', this.checked)">
                        <div class="w-9 h-5 bg-slate-700 peer-focus:outline-none rounded-full peer peer-checked:after:translate-x-full rtl:peer-checked:after:-translate-x-full peer-checked:after:border-white after:content-[''] after:absolute after:top-[2px] after:start-[2px] after:bg-white after:border-gray-300 after:border after:rounded-full after:h-4 after:w-4 after:transition-all peer-checked:bg-blue-600"></div>
                    </label>
                </div>
                <div class="space-y-2 mb-6">
                    <div class="flex justify-between text-xs">
                        <span class="text-slate-500">Issue ID</span>
                        <span class="text-slate-300 font-medium">${pub.issue_id}</span>
                    </div>
                    <div class="flex justify-between text-xs">
                        <span class="text-slate-500">Max Scale</span>
                        <span class="text-slate-300 font-medium">${pub.max_scale}</span>
                    </div>
                    <div class="flex justify-between text-xs">
                        <span class="text-slate-500">Language</span>
                        <span class="text-slate-300 font-medium uppercase">${pub.language}</span>
                    </div>
                </div>
                <div class="flex gap-2">
                    <button onclick="showEditPublicationForm('${pub.name}')" class="flex-1 px-3 py-1.5 bg-slate-800 hover:bg-slate-700 text-slate-300 rounded-md text-xs font-medium transition-colors">Edit</button>
                    <button onclick="deletePublication('${pub.name}')" class="px-3 py-1.5 bg-red-900/20 hover:bg-red-900/40 text-red-500 rounded-md text-xs font-medium transition-colors">Delete</button>
                </div>
            `;
            list.appendChild(card);
            
            const option = document.createElement('option');
            option.value = pub.name;
            option.textContent = displayName;
            select.appendChild(option);
        });
    } catch (error) {
        console.error('Error loading publications:', error);
    }
}

async function togglePublication(name, enabled) {
    try {
        await fetch(`/api/publications/${name}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ enabled })
        });
        loadPublications();
    } catch (error) {
        console.error('Error toggling publication:', error);
        loadPublications();
    }
}

async function deletePublication(name) {
    if (!await showConfirm(`Are you sure you want to delete publication "${name}"?`)) return;
    try {
        await fetch(`/api/publications/${name}`, { method: 'DELETE' });
        loadPublications();
    } catch (error) {
        console.error('Error deleting publication:', error);
    }
}

function showEditPublicationForm(name) {
    const pub = publications.find(p => p.name === name);
    if (!pub) return;
    
    document.getElementById('editName').value = pub.name;
    document.getElementById('editDisplayName').value = pub.display_name || '';
    document.getElementById('editIssueId').value = pub.issue_id;
    document.getElementById('editMaxScale').value = pub.max_scale;
    document.getElementById('editLanguage').value = pub.language;
    
    openModal('modal-edit-publication');
}

async function addPublication(event) {
    event.preventDefault();
    const data = {
        name: document.getElementById('newName').value,
        display_name: document.getElementById('newDisplayName').value || null,
        issue_id: document.getElementById('newIssueId').value,
        max_scale: parseInt(document.getElementById('newMaxScale').value),
        language: document.getElementById('newLanguage').value
    };
    try {
        const res = await fetch('/api/publications', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        if (!res.ok) {
            const err = await res.json();
            throw new Error(err.detail || 'Failed to add publication');
        }
        closeModal('modal-add-publication');
        loadPublications();
        event.target.reset();
    } catch (error) {
        await showAlert(error.message);
    }
}

async function updatePublication(event) {
    event.preventDefault();
    const name = document.getElementById('editName').value;
    const data = {
        display_name: document.getElementById('editDisplayName').value || null,
        issue_id: document.getElementById('editIssueId').value,
        max_scale: parseInt(document.getElementById('editMaxScale').value),
        language: document.getElementById('editLanguage').value
    };
    try {
        await fetch(`/api/publications/${name}`, {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(data)
        });
        closeModal('modal-edit-publication');
        loadPublications();
    } catch (error) {
        await showAlert('Error updating publication');
    }
}

function addDateInput(value = '') {
    const container = document.getElementById('manualDatesContainer');
    const div = document.createElement('div');
    div.className = 'flex items-center space-x-2';
    div.innerHTML = `
        <input type="date" name="manualDate" value="${value}" required class="flex-1 px-3 py-2 bg-slate-800 border border-slate-700 rounded-md text-slate-200 focus:ring-blue-500 focus:border-blue-500 outline-none [color-scheme:dark]">
        <button type="button" onclick="this.parentElement.remove()" class="text-slate-500 hover:text-red-500 p-1">
            <svg class="h-5 w-5" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M6 18L18 6M6 6l12 12" />
            </svg>
        </button>
    `;
    container.appendChild(div);
}

async function manualDownload(event) {
    event.preventDefault();
    const publication_name = document.getElementById('manualPub').value;
    const dateInputs = document.getElementsByName('manualDate');
    const dates = Array.from(dateInputs)
        .map(input => input.value.replace(/-/g, ''))
        .filter(val => val !== '');

    if (dates.length === 0) {
        await showAlert('Please add at least one date');
        return;
    }

    try {
        await fetch('/api/download', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ publication_name, dates })
        });
        await showAlert(`Queued ${dates.length} downloads`);
        closeModal('modal-manual-download');
        event.target.reset();
        document.getElementById('manualDatesContainer').innerHTML = '';
        loadWorkflow(1);
    } catch (error) {
        await showAlert('Error queuing downloads');
    }
}

async function deleteWorkflow(publication_name, key) {
    if (!await showConfirm(`Are you sure you want to delete this workflow record?`)) return;
    try {
        const response = await fetch(`/api/workflow/${publication_name}/${key}`, {
            method: 'DELETE'
        });
        if (!response.ok) throw new Error('Failed to delete workflow');
        loadWorkflow(currentPage, document.getElementById('workflowSearch').value);
    } catch (error) {
        console.error('Error deleting workflow:', error);
        await showAlert('Error deleting workflow');
    }
}

async function loadWorkflow(page = 1, search = '') {
    try {
        const params = new URLSearchParams({ page, limit: workflowsPerPage, search });
        const response = await fetch(`/api/workflow?${params}`);
        const data = await response.json();
        
        allWorkflows = data.workflows;
        currentPage = page;
        renderWorkflows(allWorkflows);
        renderPagination(currentPage, data.total_pages);
    } catch (error) {
        console.error('Error loading workflow:', error);
    }
}

function searchWorkflows() {
    currentPage = 1;
    loadWorkflow(currentPage, document.getElementById('workflowSearch').value);
}

function renderWorkflows(workflows) {
    const list = document.getElementById('workflowList');
    const noWorkflows = document.getElementById('no-workflows');
    list.innerHTML = '';
    
    if (workflows.length === 0) {
        noWorkflows.classList.remove('hidden');
        return;
    }
    noWorkflows.classList.add('hidden');
    
    workflows.forEach(wf => {
        const pub = publications.find(p => p.name === wf.publication_name);
        const pubDisplayName = pub ? getPublicationDisplayName(pub) : parsePublicationName(wf.publication_name);
        
        const tr = document.createElement('tr');
        tr.className = 'hover:bg-slate-800/30 transition-colors';
        
        const statusHtml = `
            <div class="flex items-center justify-center space-x-2">
                ${wf.downloaded ?
                    '<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-green-900/30 text-green-500 border border-green-900/50">DOWNLOADED</span>' :
                    '<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-slate-800 text-slate-500 border border-slate-700">PENDING</span>'}
                ${wf.ocr_processed ?
                    '<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-blue-900/30 text-blue-400 border border-blue-900/50">OCR</span>' :
                    '<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-slate-800 text-slate-500 border border-slate-700">NO OCR</span>'}
                ${wf.uploaded ?
                    '<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-purple-900/30 text-purple-400 border border-purple-900/50">UPLOADED</span>' :
                    '<span class="px-2 py-0.5 rounded text-[10px] font-bold bg-slate-800 text-slate-500 border border-slate-700">NOT UPLOADED</span>'}
            </div>
        `;

        tr.innerHTML = `
            <td class="px-6 py-4 whitespace-nowrap">
                <div class="text-sm font-medium text-white">${pubDisplayName}</div>
                <div class="text-xs text-slate-500 font-mono">${wf.publication_name}</div>
            </td>
            <td class="px-6 py-4 whitespace-nowrap text-sm text-slate-400">
                ${parsePublicationDate(wf.key)}
            </td>
            <td class="px-6 py-4 whitespace-nowrap text-center">
                ${statusHtml}
            </td>
            <td class="px-6 py-4 whitespace-nowrap text-right text-sm font-medium">
                <div class="flex items-center justify-end space-x-3">
                    ${wf.uploaded ? `
                        <a href="/api/workflow/${wf.publication_name}/${getDateFromKey(wf.key)}" target="_blank" class="text-blue-500 hover:text-blue-400 inline-flex items-center">
                            <svg class="h-4 w-4 mr-1" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M4 16v1a3 3 0 003 3h10a3 3 0 003-3v-1m-4-4l-4 4m0 0l-4-4m4 4V4" />
                            </svg>
                        </a>
                    ` : ''}
                    <button onclick="deleteWorkflow('${wf.publication_name}', '${wf.key}')" class="text-slate-500 hover:text-red-500 transition-colors" title="Delete Workflow">
                        <svg class="h-4 w-4" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                            <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M19 7l-.867 12.142A2 2 0 0116.138 21H7.862a2 2 0 01-1.995-1.858L5 7m5 4v6m4-6v6m1-10V4a1 1 0 00-1-1h-4a1 1 0 00-1 1v3M4 7h16" />
                        </svg>
                    </button>
                </div>
            </td>
        `;
        list.appendChild(tr);
    });
}

function renderPagination(currentPage, totalPages) {
    const pagination = document.getElementById('workflowPagination');
    if (totalPages <= 1) {
        pagination.innerHTML = '';
        return;
    }
    
    const search = document.getElementById('workflowSearch').value;
    
    pagination.innerHTML = `
        <div class="flex-1 flex justify-between sm:hidden">
            <button onclick="loadWorkflow(${currentPage - 1}, '${search}')" ${currentPage === 1 ? 'disabled' : ''} class="relative inline-flex items-center px-4 py-2 border border-slate-700 text-sm font-medium rounded-md text-slate-400 bg-slate-800 hover:bg-slate-700 disabled:opacity-50">Previous</button>
            <button onclick="loadWorkflow(${currentPage + 1}, '${search}')" ${currentPage === totalPages ? 'disabled' : ''} class="ml-3 relative inline-flex items-center px-4 py-2 border border-slate-700 text-sm font-medium rounded-md text-slate-400 bg-slate-800 hover:bg-slate-700 disabled:opacity-50">Next</button>
        </div>
        <div class="hidden sm:flex-1 sm:flex sm:items-center sm:justify-between">
            <div>
                <p class="text-sm text-slate-500">
                    Page <span class="font-medium text-slate-300">${currentPage}</span> of <span class="font-medium text-slate-300">${totalPages}</span>
                </p>
            </div>
            <div>
                <nav class="relative z-0 inline-flex rounded-md shadow-sm -space-x-px" aria-label="Pagination">
                    <button onclick="loadWorkflow(1, '${search}')" ${currentPage === 1 ? 'disabled' : ''} class="relative inline-flex items-center px-2 py-2 rounded-l-md border border-slate-700 bg-slate-800 text-sm font-medium text-slate-500 hover:bg-slate-700 disabled:opacity-50">«</button>
                    <button onclick="loadWorkflow(${currentPage - 1}, '${search}')" ${currentPage === 1 ? 'disabled' : ''} class="relative inline-flex items-center px-4 py-2 border border-slate-700 bg-slate-800 text-sm font-medium text-slate-500 hover:bg-slate-700 disabled:opacity-50">Previous</button>
                    <button onclick="loadWorkflow(${currentPage + 1}, '${search}')" ${currentPage === totalPages ? 'disabled' : ''} class="relative inline-flex items-center px-4 py-2 border border-slate-700 bg-slate-800 text-sm font-medium text-slate-500 hover:bg-slate-700 disabled:opacity-50">Next</button>
                    <button onclick="loadWorkflow(${totalPages}, '${search}')" ${currentPage === totalPages ? 'disabled' : ''} class="relative inline-flex items-center px-2 py-2 rounded-r-md border border-slate-700 bg-slate-800 text-sm font-medium text-slate-500 hover:bg-slate-700 disabled:opacity-50">»</button>
                </nav>
            </div>
        </div>
    `;
}

// Log viewer
function _logColorClass(line) {
    if (/ ERROR /i.test(line)) return 'text-red-400';
    if (/ WARNING /i.test(line)) return 'text-amber-400';
    if (/ DEBUG /i.test(line)) return 'text-slate-500';
    return 'text-slate-300';
}

function _renderLineSpan(line) {
    const span = document.createElement('span');
    span.className = _logColorClass(line) + ' block';
    span.textContent = line;
    return span;
}

function _bufferPush(category, line) {
    const buf = logBuffers[category] || (logBuffers[category] = []);
    buf.push(line);
    if (buf.length > LOG_BUFFER_MAX) {
        buf.splice(0, buf.length - LOG_BUFFER_MAX);
    }
}

function _appendLogLine(category, line) {
    _bufferPush(category, line);
    const pre = document.getElementById(`log-pre-${category}`);
    if (!pre) return;
    // Newest first: insert at the top. If the reader has scrolled down to older lines,
    // shift the scroll by the added height so the view doesn't jump.
    const atTop = pre.scrollTop < 40;
    const before = pre.scrollHeight;
    pre.insertBefore(_renderLineSpan(line), pre.firstChild);
    while (pre.children.length > LOG_BUFFER_MAX) {
        pre.removeChild(pre.lastChild);
    }
    if (!atTop) {
        pre.scrollTop += pre.scrollHeight - before;
    }
}

function _renderBufferInto(pre, category) {
    // The buffer is chronological; the column shows newest first.
    const buf = logBuffers[category] || [];
    const frag = document.createDocumentFragment();
    for (let i = buf.length - 1; i >= 0; i--) {
        frag.appendChild(_renderLineSpan(buf[i]));
    }
    pre.appendChild(frag);
    pre.scrollTop = 0;
}

function _buildLogColumn(category) {
    const label = LOG_CATEGORY_LABELS[category] || category;
    const collapsed = logCollapsed.has(category);

    const col = document.createElement('div');
    col.id = `log-col-${category}`;
    col.dataset.category = category;

    if (collapsed) {
        col.className = 'flex-none w-10 bg-slate-900 border border-slate-800 rounded-lg flex flex-col items-center py-3 cursor-pointer select-none hover:border-slate-700 transition-colors';
        col.onclick = () => toggleLogColumn(category);
        col.innerHTML = `
            <svg class="h-4 w-4 text-slate-500 mb-2 flex-none" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M9 5l7 7-7 7" />
            </svg>
            <span class="text-[10px] font-semibold text-slate-500 uppercase tracking-wider" style="writing-mode:vertical-rl;text-orientation:mixed;">${label}</span>
        `;
    } else {
        col.className = 'flex-1 min-w-0 bg-slate-900 border border-slate-800 rounded-lg flex flex-col overflow-hidden';
        col.innerHTML = `
            <div onclick="toggleLogColumn('${category}')" title="Click to collapse" class="flex items-center justify-between px-3 py-2 border-b border-slate-800 flex-none cursor-pointer select-none hover:bg-slate-800/40 transition-colors">
                <span class="text-xs font-semibold text-slate-400 uppercase tracking-wider">${label}</span>
                <svg class="h-4 w-4 text-slate-600" fill="none" viewBox="0 0 24 24" stroke="currentColor">
                    <path stroke-linecap="round" stroke-linejoin="round" stroke-width="2" d="M15 19l-7-7 7-7" />
                </svg>
            </div>
            <pre id="log-pre-${category}" class="flex-1 overflow-y-auto text-xs font-mono p-2 whitespace-pre-wrap break-all leading-5"></pre>
        `;
        // Populate from in-memory buffer so restored columns are not empty
        const pre = col.querySelector(`#log-pre-${category}`);
        _renderBufferInto(pre, category);
    }
    return col;
}

function toggleLogColumn(category) {
    if (logCollapsed.has(category)) {
        logCollapsed.delete(category);
    } else {
        logCollapsed.add(category);
    }
    try { localStorage.setItem('logCollapsed', JSON.stringify([...logCollapsed])); } catch (_) {}

    const container = document.getElementById('log-columns');
    const existing = document.getElementById(`log-col-${category}`);
    const newCol = _buildLogColumn(category);
    container.replaceChild(newCol, existing);
}

function stopLogStreams() {
    Object.values(logStreams).forEach(es => { try { es.close(); } catch (_) {} });
    logStreams = {};
}

async function loadLogs() {
    stopLogStreams();

    // Restore collapsed state
    try {
        const saved = JSON.parse(localStorage.getItem('logCollapsed') || '[]');
        logCollapsed = new Set(saved);
    } catch (_) { logCollapsed = new Set(); }

    // Reset in-memory buffers for a clean reload
    LOG_CATEGORIES.forEach(cat => { logBuffers[cat] = []; });

    // Backfill buffers first (so columns render with content immediately, even when collapsed)
    await Promise.all(LOG_CATEGORIES.map(async cat => {
        try {
            const res = await fetch(`/api/logs/${cat}?lines=500`);
            const data = await res.json();
            data.lines.forEach(line => _bufferPush(cat, line));
        } catch (_) {}
    }));

    // Build columns (expanded ones populate from buffer in _buildLogColumn)
    const container = document.getElementById('log-columns');
    container.innerHTML = '';
    LOG_CATEGORIES.forEach(cat => {
        container.appendChild(_buildLogColumn(cat));
    });

    // Open SSE streams for all categories (including collapsed — so expanding shows live content)
    LOG_CATEGORIES.forEach(cat => {
        const es = new EventSource(`/api/logs/${cat}/stream`);
        es.onmessage = (event) => _appendLogLine(cat, event.data);
        es.onerror = () => {};
        logStreams[cat] = es;
    });
}

// Helpers
function getPublicationDisplayName(pub) {
    return pub.display_name || parsePublicationName(pub.name);
}

function parsePublicationName(name) {
    return name.split('-').map(word => word.charAt(0).toUpperCase() + word.slice(1)).join(' ');
}

function getDateFromKey(keyStr) {
    return keyStr.slice(4, 12);
}

function parsePublicationDate(keyStr) {
    const dateStr = getDateFromKey(keyStr);
    const year = dateStr.slice(0, 4);
    const month = dateStr.slice(4, 6);
    const day = dateStr.slice(6, 8);
    return `${day}/${month}/${year}`;
}

// Settings
let mlolCredentials = [];

function escapeHtml(value) {
    const div = document.createElement('div');
    div.textContent = value == null ? '' : String(value);
    return div.innerHTML;
}

async function apiJson(url, options = {}) {
    const res = await fetch(url, {
        headers: { 'Content-Type': 'application/json' },
        ...options,
    });
    if (!res.ok) {
        let detail = `Request failed (${res.status})`;
        try { detail = (await res.json()).detail || detail; } catch (e) { /* not JSON */ }
        throw new Error(detail);
    }
    return res.json();
}

// "YYYYMMDD" <-> "YYYY-MM-DD" (the date input format)
const compactToIsoDate = s => (s && s.length === 8) ? `${s.slice(0, 4)}-${s.slice(4, 6)}-${s.slice(6, 8)}` : '';
const isoToCompactDate = s => (s || '').replace(/-/g, '');

const TELEGRAM_PLAIN_KEYS = ['TELEGRAM_API_ID', 'TELEGRAM_CHANNEL', 'TELEGRAM_CHAT_ID'];
const TELEGRAM_SECRET_KEYS = ['TELEGRAM_API_HASH', 'TELEGRAM_BOT_TOKEN'];

async function loadSettings() {
    try {
        const data = await apiJson('/api/settings');
        const v = data.values;
        TELEGRAM_PLAIN_KEYS.forEach(k => { document.getElementById(`set-${k}`).value = v[k] || ''; });
        TELEGRAM_SECRET_KEYS.forEach(k => {
            const input = document.getElementById(`set-${k}`);
            input.value = '';
            input.placeholder = data.secrets[k] ? '•••••••• (set — leave blank to keep)' : 'Not set';
        });
        document.getElementById('set-THRESHOLD_DATE').value = compactToIsoDate(v.THRESHOLD_DATE);
        document.getElementById('set-SCHEDULER_TIME').value = v.SCHEDULER_TIME || '';
        document.getElementById('set-MIN_SCALE').value = v.MIN_SCALE || '';
        window.defaultMlolWebsite = data.default_mlol_website;
    } catch (error) {
        console.error('Error loading settings:', error);
    }
    await loadMlolCredentials();
}

async function saveSettings(event, group) {
    event.preventDefault();
    const values = {};
    if (group === 'telegram') {
        [...TELEGRAM_PLAIN_KEYS, ...TELEGRAM_SECRET_KEYS].forEach(k => {
            values[k] = document.getElementById(`set-${k}`).value;
        });
    } else {
        values.THRESHOLD_DATE = isoToCompactDate(document.getElementById('set-THRESHOLD_DATE').value);
        values.SCHEDULER_TIME = document.getElementById('set-SCHEDULER_TIME').value;
        values.MIN_SCALE = document.getElementById('set-MIN_SCALE').value;
    }
    try {
        await apiJson('/api/settings', { method: 'PUT', body: JSON.stringify({ values }) });
        await loadSettings();
        checkHealth();
        await showAlert('Settings saved.', 'Settings');
    } catch (error) {
        await showAlert(error.message, 'Could not save');
    }
}

async function loadMlolCredentials() {
    try {
        mlolCredentials = await apiJson('/api/mlol-credentials');
    } catch (error) {
        console.error('Error loading MLOL credentials:', error);
        return;
    }
    const list = document.getElementById('mlolCredentialsList');
    list.innerHTML = '';
    document.getElementById('mlolCredentialsEmpty').classList.toggle('hidden', mlolCredentials.length > 0);

    const iconBtn = 'px-2 py-1 bg-slate-800 hover:bg-slate-700 text-slate-300 rounded text-xs disabled:opacity-30 disabled:hover:bg-slate-800';
    mlolCredentials.forEach((c, i) => {
        const badge = c.invalid
            ? '<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-red-900/30 text-red-400">Invalid</span>'
            : '<span class="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-emerald-900/30 text-emerald-400">Active</span>';
        const detail = c.invalid
            ? `${escapeHtml(c.invalid_reason || 'Rejected')}${c.invalidated_at ? ' · ' + new Date(c.invalidated_at).toLocaleString() : ''}`
            : (c.last_success_at ? `Last successful login ${new Date(c.last_success_at).toLocaleString()}` : 'Not used yet');
        const li = document.createElement('li');
        li.className = `px-6 py-4 flex flex-wrap items-center gap-3 ${c.invalid ? 'opacity-80' : ''}`;
        li.innerHTML = `
            <span class="text-xs text-slate-500 w-5">${i + 1}.</span>
            <div class="flex-1 min-w-[12rem]">
                <div class="flex items-center gap-2">
                    <span class="text-sm font-medium text-white">${escapeHtml(c.username)}</span>${badge}
                </div>
                <p class="text-xs text-slate-500 font-mono truncate">${escapeHtml(c.website)}</p>
                <p class="text-xs ${c.invalid ? 'text-red-400/80' : 'text-slate-500'}">${detail}</p>
            </div>
            <div class="flex items-center gap-1">
                <button class="${iconBtn}" title="Move up" ${i === 0 ? 'disabled' : ''} onclick="moveMlolCredential(${c.id}, 'up')">↑</button>
                <button class="${iconBtn}" title="Move down" ${i === mlolCredentials.length - 1 ? 'disabled' : ''} onclick="moveMlolCredential(${c.id}, 'down')">↓</button>
                <button class="${iconBtn}" onclick="showMlolCredentialForm(${c.id})">Edit</button>
                <button class="${iconBtn}" onclick="setMlolCredentialInvalid(${c.id}, ${!c.invalid})">${c.invalid ? 'Re-enable' : 'Disable'}</button>
                <button class="px-2 py-1 bg-red-900/20 hover:bg-red-900/40 text-red-500 rounded text-xs" onclick="deleteMlolCredential(${c.id})">Delete</button>
            </div>`;
        list.appendChild(li);
    });
}

function showMlolCredentialForm(id = null) {
    const cred = id == null ? null : mlolCredentials.find(c => c.id === id);
    document.getElementById('mlolModalTitle').textContent = cred ? 'Edit MLOL credential' : 'Add MLOL credential';
    document.getElementById('mlolCredId').value = cred ? cred.id : '';
    document.getElementById('mlolWebsite').value = cred ? cred.website : (window.defaultMlolWebsite || '');
    document.getElementById('mlolUsername').value = cred ? cred.username : '';
    const pwd = document.getElementById('mlolPassword');
    pwd.value = '';
    pwd.required = !cred;
    document.getElementById('mlolPasswordHint').classList.toggle('hidden', !cred);
    openModal('modal-mlol-credential');
}

async function saveMlolCredential(event) {
    event.preventDefault();
    const id = document.getElementById('mlolCredId').value;
    const body = {
        website: document.getElementById('mlolWebsite').value,
        username: document.getElementById('mlolUsername').value,
        password: document.getElementById('mlolPassword').value,
    };
    try {
        await apiJson(id ? `/api/mlol-credentials/${id}` : '/api/mlol-credentials', {
            method: id ? 'PATCH' : 'POST',
            body: JSON.stringify(body),
        });
        closeModal('modal-mlol-credential');
        await loadMlolCredentials();
    } catch (error) {
        await showAlert(error.message, 'Could not save');
    }
}

async function moveMlolCredential(id, direction) {
    try {
        await apiJson(`/api/mlol-credentials/${id}/move`, { method: 'POST', body: JSON.stringify({ direction }) });
        await loadMlolCredentials();
    } catch (error) {
        await showAlert(error.message);
    }
}

async function setMlolCredentialInvalid(id, invalid) {
    try {
        await apiJson(`/api/mlol-credentials/${id}`, { method: 'PATCH', body: JSON.stringify({ invalid }) });
        await loadMlolCredentials();
    } catch (error) {
        await showAlert(error.message);
    }
}

async function deleteMlolCredential(id) {
    const cred = mlolCredentials.find(c => c.id === id);
    if (!await showConfirm(`Delete the credential for ${cred ? cred.username : 'this account'}?`)) return;
    try {
        await apiJson(`/api/mlol-credentials/${id}`, { method: 'DELETE' });
        await loadMlolCredentials();
    } catch (error) {
        await showAlert(error.message);
    }
}

// Initialize
async function init() {
    await loadPublications();
    checkHealth();
    loadThreads();
    loadWorkflow();

    setInterval(() => {
        checkHealth();
        loadThreads();
        const isWorkflows = !document.getElementById('section-workflows').classList.contains('hidden');
        if (isWorkflows) loadWorkflow(currentPage, document.getElementById('workflowSearch').value);
    }, refreshInterval);
}

init();
