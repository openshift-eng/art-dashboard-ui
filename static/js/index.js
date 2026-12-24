'use strict';

function updateSummary(container) {
    if (container.dataset.role !== 'node') return;
    const cell = container.closest('tr').previousElementSibling.querySelector('.kernel');
    if (cell.dataset.cached) return;
    const rows = [...container.querySelectorAll('.pullspec')];
    if (!rows.length) {
        cell.textContent = 'Node lookup unavailable';
        return;
    }
    const groups = new Map();
    for (const row of rows) {
        const version = row.dataset.version || 'Loading kernel…';
        if (!groups.has(version)) groups.set(version, []);
        groups.get(version).push(row.dataset.arch);
    }
    cell.replaceChildren();
    const reported = [...groups.keys()].filter(version => /^\d/.test(version));
    if (reported.length > 1) cell.append(element('strong', 'Cross-arch split', 'warning'));
    for (const [version, arches] of groups) {
        const line = document.createElement('code');
        line.textContent = groups.size === 1 ? version : `${arches.join(', ')} · ${version}`;
        cell.append(line);
    }
}

function renderKernels(cell, result) {
    const row = cell.closest('.pullspec');
    const primary = result.kernels.filter(rpm => ['kernel-core', 'kernel-rt-core', 'kernel-64k-core'].includes(rpm.name));
    if (!primary.length) primary.push(...result.kernels.filter(rpm => rpm.name === 'kernel'));
    const versions = [...new Set(primary.map(rpm => rpm.version))];
    row.dataset.version = versions.join(', ') || 'No kernel core';
    if (!result.kernels.length) {
        cell.textContent = result.package_count === 0 ? 'Empty extensions manifest' : 'No kernel RPMs';
    }
    for (const rpm of result.kernels) {
        const code = document.createElement('code');
        code.textContent = rpm.nevra;
        code.dataset.nevra = rpm.nevra;
        cell.append(code);
    }
    linkKernels(row);
    updateSummary(row.closest('[data-role]'));
}

async function loadKernels(container, row, ref) {
    const url = new URL(container.dataset.kernel, location.href);
    url.searchParams.set('arch', row.dataset.arch);
    url.searchParams.set('digest', ref.split('@')[1]);
    const cell = document.createElement('div');
    cell.className = 'kernel-rpms';
    cell.dataset.loading = 'Loading kernel RPMs…';
    cell.setAttribute('aria-live', 'polite');
    row.append(cell);
    await loadMetadata(cell, url, result => renderKernels(cell, result));
    if (!row.dataset.version) {
        row.dataset.version = 'Unavailable';
        updateSummary(container);
    }
}

async function loadImage(container) {
    if (!container || container.dataset.started) return;
    container.dataset.started = 'true';
    await loadMetadata(container, container.dataset.pullspecs, result => renderPullspecs(container, result.pullspecs));
    updateSummary(container);
}

function renderPullspecs(container, pullspecs) {
    for (const [arch, ref] of Object.entries(pullspecs)) {
        const row = document.createElement('div');
        row.className = 'pullspec';
        row.dataset.arch = arch;
        row.brew = container.evidence?.[arch]?.kernels;
        const name = document.createElement('strong');
        name.textContent = arch;
        const code = document.createElement('code');
        if (ref) {
            const [repository, digest] = ref.split('@');
            code.append(repository, document.createElement('wbr'), '@' + digest);
        } else {
            code.textContent = 'Missing platform';
            row.dataset.version = 'Missing platform';
        }
        row.append(name, code);
        if (ref) {
            const image = container.closest('section').querySelector('h3').textContent;
            row.append(copyButton(code, `Copy ${image} pullspec for ${arch}`));
        }
        container.append(row);
        if (ref) loadKernels(container, row, ref);
    }
}

function toggleBuild(event) {
    const button = event.target.closest('.toggle');
    if (!button) return;
    const panel = document.getElementById(button.getAttribute('aria-controls'));
    panel.hidden = !panel.hidden;
    button.setAttribute('aria-expanded', String(!panel.hidden));
    if (!panel.hidden) openPanel(panel);
}

function reportURL(panel) {
    const report = new URL(panel.querySelector('[data-report]').dataset.report, location.href);
    const image = panel.querySelector('[data-pullspecs]');
    if (image) report.searchParams.set('observed', new URL(image.dataset.pullspecs, location.href).searchParams.get('observed'));
    return report;
}

function showFindings(status, data) {
    if (!status) return;
    status.dataset.complete = String(!data.unavailable.length);
    status.replaceChildren();
    const kinds = new Set(data.issues.map(issue => {
        if (issue.arches) return issue.kind + ' · ' + issue.package + ' · ' + issue.arches.join(', ');
        const arch = issue.detail.split(' · ')[0];
        return ['x86_64', 'aarch64', 'ppc64le', 's390x'].includes(arch) ? arch + ' · ' + issue.kind : issue.kind;
    }));
    if (data.unavailable.length) kinds.add('Partial checks');
    if (kinds.size) {
        for (const kind of kinds) status.append(element('span', kind, 'warning'));
    } else {
        status.append(element('span', 'No kernel split detected', 'success'));
    }
}

function showDtkWarnings(cell, data) {
    cell.replaceChildren();
    for (const dtk of data.dtks) {
        if (!dtk.unmatched.length || !dtk.kernels.length) continue;
        const kind = dtk.pinned ? 'DTK mismatch' : 'DTK candidate mismatch';
        const warning = element('span', kind, 'warning');
        warning.title = dtk.target + ' requires ' + dtk.unmatched.join(', ');
        cell.append(warning);
    }
}

function dtkDetails(dtk, build) {
    if (!dtk.unmatched.length || !dtk.kernels.length) {
        return external((dtk.pinned ? 'DTK · ' : 'DTK candidate · ') + dtk.nvr, dtk.url);
    }
    const message = element('div', '', 'dtk-mismatch warning');
    message.append(dtk.pinned ? 'Pinned DTK build for ' + dtk.target + ' ' : 'Latest DTK build at the time of publication ',
        external(dtk.nvr, dtk.url));
    for (const [prefix, label] of [['kernel-devel-', 'kernel'], ['kernel-rt-devel-', 'real-time kernel']]) {
        const versions = rpms => rpms.filter(rpm => rpm.startsWith(prefix)).map(rpm => rpm.slice(prefix.length));
        const expected = versions(dtk.unmatched);
        if (!expected.length) continue;
        const actual = versions(dtk.kernels);
        const line = element('div');
        if (actual.length) line.append('DTK has ' + label + ' ', element('code', actual.join(', ')));
        else line.append('DTK has no recorded ' + prefix.slice(0, -1) + ' RPM');
        line.append(', while RHCOS build ', element('code', build), ' has ' + label + ' ',
            element('code', expected.join(', ')), '.');
        message.append(line);
    }
    return message;
}

function preview(row) {
    const status = row.querySelector('.split-status');
    const panel = row.nextElementSibling;
    if (!panel.hidden) return;
    const dtk = row.querySelector('.dtk-status');
    if (dtk) {
        const url = reportURL(panel);
        url.searchParams.set('view', 'dtk');
        loadMetadata(dtk, url, data => showDtkWarnings(dtk, data));
    }
    if (status?.dataset.complete === 'true') return;
    loadImage(panel.querySelector('[data-role="node"]'));
}

function openPanel(panel) {
    loadImage(panel.querySelector('[data-role="node"]'));
    loadImage(panel.querySelector('[data-role="extensions"]'));
    const links = panel.querySelector('[data-report]');
    if (links.dataset.started) return;
    links.dataset.started = 'true';
    const status = panel.closest('tr').previousElementSibling.querySelector('.split-status');
    const url = reportURL(panel);
    if (status && status.dataset.complete !== 'true') {
        // Publish the verdict independently of slower DTK and Brew lookups.
        const splits = new URL(url);
        splits.searchParams.set('view', 'splits');
        loadMetadata(status, splits, result => showFindings(status, result));
    }
    url.searchParams.set('view', 'evidence');
    const summary = element('span');
    summary.dataset.loading = 'Checking DTK compatibility and Brew availability…';
    links.append(summary);
    loadMetadata(summary, url, data => {
        summary.remove();
        const preview = panel.closest('tr').previousElementSibling.querySelector('.dtk-status');
        if (preview) {
            // A pin found during full lookup supersedes the stream candidate.
            const final = preview.cloneNode(false);
            preview.replaceWith(final);
            showDtkWarnings(final, data);
        }
        if (data.dtk_configured && !data.dtk_snapshot?.exported) {
            links.append(element('span', 'DTK comparison unavailable · no snapshot', 'warning'));
        }
        for (const dtk of data.dtks) links.append(dtkDetails(dtk, data.id));
        for (const [role, image] of Object.entries(data.images)) {
            for (const [arch, platform] of Object.entries(image.platforms)) {
                const group = panel.querySelector(`[data-role="${role}"]`);
                if (group) group.evidence = image.platforms;
                const row = panel.querySelector(`[data-role="${role}"] [data-arch="${arch}"]`);
                if (!row) continue;
                row.brew = platform.kernels;
                linkKernels(row);
            }
        }
    });
}

function linkKernels(row) {
    if (!row.brew) return;
    for (const code of row.querySelectorAll('[data-nevra]')) {
        const rpm = row.brew.find(item => item.nevra === code.dataset.nevra);
        if (rpm) code.replaceChildren(kernelLink(rpm));
    }
}

const narrow = window.matchMedia('(max-width: 600px)');
let collapsed = narrow.matches;

function updateSidebar() {
    const sidebar = document.querySelector('#sidebar');
    if (!sidebar) return;
    sidebar.classList.toggle('collapsed', collapsed);
    const toggle = sidebar.querySelector('#toggleButton');
    toggle.textContent = collapsed ? '❯' : '❮';
    toggle.setAttribute('aria-expanded', String(!collapsed));
}

document.addEventListener('click', event => {
    if (event.target.closest('#toggleButton')) {
        collapsed = !collapsed;
        updateSidebar();
    }
});
narrow.addEventListener('change', () => {
    collapsed = narrow.matches;
    updateSidebar();
});

function replaceWorkspace(main) {
    document.title = main.ownerDocument.title;
    document.querySelector('main').replaceWith(main);
    updateSidebar();
}

async function fetchHistory(url, initial = false) {
    for (let attempt = 0; attempt < 100; attempt++) {
        const response = await fetch(url, {cache: 'no-store', signal: AbortSignal.timeout(15000)});
        const html = await response.text();
        const result = new DOMParser().parseFromString(html, 'text/html');
        const main = result.querySelector('main');
        if (!main) throw new Error('Missing history');
        if (response.status !== 202) return main;
        if (initial && !document.querySelector('nav') && main.querySelector('nav')) {
            // Make stream navigation available while the first registry scan is running.
            replaceWorkspace(main);
        }
        await delay(Math.min(500 * (attempt + 1), 3000));
    }
    throw new Error('History timed out');
}

async function loadMore(event) {
    event.preventDefault();
    const link = event.currentTarget;
    if (link.getAttribute('aria-disabled') === 'true') return;
    link.setAttribute('aria-disabled', 'true');
    const refresh = document.querySelector('#refresh');
    refresh.disabled = true;
    const progress = document.querySelector('#progress');
    progress.textContent = 'Loading more builds…';
    try {
        const url = new URL(link.href);
        url.searchParams.set('observed', document.querySelector('.history').dataset.observed);
        const next = await fetchHistory(url);
        const table = next.querySelector('.history');
        if (!table || table.dataset.observed !== document.querySelector('.history').dataset.observed) {
            progress.textContent = 'History changed or is unavailable. Reload to refresh.';
            return;
        }
        const rows = [...table.querySelectorAll('tbody tr')];
        document.querySelector('tbody').append(...rows);
        for (const row of rows) {
            if (row.matches('tr.build')) preview(row);
        }
        const more = next.querySelector('#load-more');
        if (more) link.href = more.href;
        else link.remove();
        progress.textContent = `${document.querySelectorAll('tbody tr.build').length} of ${progress.dataset.total} shown`;
    } catch {
        progress.textContent = 'Unable to load more builds. Try again.';
    } finally {
        link.removeAttribute('aria-disabled');
        refresh.disabled = false;
    }
}

async function refreshGroup(event) {
    const button = event.currentTarget;
    const message = document.querySelector('#refresh-status');
    const more = document.querySelector('#load-more');
    button.disabled = true;
    button.textContent = 'Refreshing…';
    message.hidden = true;
    more?.setAttribute('aria-disabled', 'true');
    try {
        for (let attempt = 0; attempt < 100; attempt++) {
            const response = await fetch(button.dataset.url, {
                method: attempt === 0 ? 'POST' : 'GET',
                cache: 'no-store',
                signal: AbortSignal.timeout(15000),
            });
            if (response.status === 202) {
                await delay(Math.min(500 * (attempt + 1), 3000));
                continue;
            }
            if (response.status === 429) {
                message.textContent = (await response.json()).error;
                return;
            }
            if (!response.ok) throw new Error('Refresh failed');
            const {url: streamUrl} = await response.json();
            const url = new URLSearchParams(location.search).has('build') ? location.href : streamUrl;
            const main = await fetchHistory(url);
            if (!main.querySelector('.history')) throw new Error('History unavailable');
            history.replaceState(null, '', url);
            replaceWorkspace(main);
            start();
            document.querySelector('#refresh').focus({preventScroll: true});
            return;
        }
        message.textContent = 'Refresh timed out. Try again.';
    } catch {
        message.textContent = 'Unable to refresh this group. Try again.';
    } finally {
        message.hidden = false;
        button.disabled = false;
        button.textContent = 'Refresh';
        more?.removeAttribute('aria-disabled');
    }
}

async function start() {
    updateSidebar();
    if (document.querySelector('main[aria-busy="true"]')) {
        try {
            const content = await fetchHistory(location.href, true);
            replaceWorkspace(content);
        } catch {
            const main = document.querySelector('main');
            main.removeAttribute('aria-busy');
            const status = main.querySelector('.loading');
            const retry = element('button', 'Retry lookup');
            retry.onclick = () => location.reload();
            status.replaceChildren('Build lookup failed or timed out.', retry);
            return;
        }
    }
    document.querySelector('tbody')?.addEventListener('click', toggleBuild);
    document.querySelector('#load-more')?.addEventListener('click', loadMore);
    document.querySelector('#refresh')?.addEventListener('click', refreshGroup);
    document.querySelectorAll('tr:not([hidden]) > .images').forEach(openPanel);
    document.querySelectorAll('tr.build').forEach(preview);
    document.querySelector('#timeline')?.addEventListener('toggle', event => {
        const timeline = event.currentTarget;
        if (!timeline.open || timeline.dataset.loaded) return;
        timeline.dataset.loaded = 'true';
        const list = timeline.querySelector('div');
        loadMetadata(list, timeline.dataset.url, result => {
            for (const build of result.builds) {
                const link = element('a', build.id);
                link.href = build.url;
                const line = element('p', build.time.slice(0, 16).replace('T', ' ') + ' UTC');
                line.append(link, 'RHEL ' + build.rhel, build.images.length < 2 ? 'Incomplete pair' : '');
                list.append(line);
            }
        });
    });
}

start();
