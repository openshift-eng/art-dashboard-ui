'use strict';

const page = document.querySelector('.comparison');
const input = document.querySelector('#filter');
const compare = document.querySelector('#compare');
const baseline = document.querySelector('#baseline');
const changes = document.querySelector('#changes');
const checks = document.querySelector('.checks');
const report = new URL(page.dataset.report, location.href);
const roles = {node: 'Node', extensions: 'Extensions'};
const filters = [];

function table(parent, headings) {
    const grid = element('table');
    const header = grid.createTHead().insertRow();
    for (const label of headings) header.append(element('th', label));
    parent.append(grid);
    return grid.createTBody();
}

function renderMatrix(data, loading = false) {
    const matrix = document.querySelector('#matrix');
    matrix.replaceChildren();
    const body = table(matrix, ['Architecture', 'Node kernel', 'Extensions kernels', 'Build gap']);
    for (const arch of data.arches) {
        const row = body.insertRow();
        row.insertCell().textContent = arch;
        const base = data.images.node.platforms[arch]?.kernels?.find(rpm => rpm.name === 'kernel-core');
        for (const image of [data.images.node, data.images.extensions]) {
            const cell = row.insertCell();
            const platform = image.platforms[arch];
            if (loading && platform?.pullspec) {
                platform.pendingCell = cell;
                cell.textContent = 'Loading kernel RPMs…';
                continue;
            }
            if (!platform?.kernels?.length) cell.textContent = platform?.kernels ? 'No kernel RPMs' : 'Unavailable';
            for (const rpm of platform?.kernels || []) {
                const link = kernelLink(rpm);
                const cross = data.issues.some(issue => issue.package === rpm.name && issue.arches?.includes(arch)
                    && data.images[issue.role] === image);
                if (cross || (base && (rpm.base_evr || rpm.evr) !== base.evr)) {
                    link.className = 'warning';
                    link.append(cross ? ' · Cross-arch split' : ' · Differs from base');
                }
                cell.append(link);
            }
        }
        const gap = data.gap_seconds?.[arch] ?? null;
        row.insertCell().textContent = gap === null ? 'Unknown' : (gap / 60).toFixed(1) + ' min';
    }
}

function updatePendingCell(cell, kernels) {
    if (!cell?.isConnected) return;
    cell.replaceChildren();
    if (!kernels.length) cell.textContent = 'No kernel RPMs';
    for (const rpm of kernels) cell.append(rpm.brew ? kernelLink(rpm) : element('code', rpm.nevra));
}

function inventory(pair, arch, role, image, observed) {
    const section = document.querySelector('#inventory').content.firstElementChild.cloneNode(true);
    pair.append(section);
    const label = roles[role] + ' · ' + arch;
    section.querySelector('h3').textContent = roles[role];
    const status = section.querySelector('[role=status]');
    const localFilter = section.querySelector('.rpm-filter');
    localFilter.setAttribute('aria-label', 'Filter RPMs for ' + label);
    const ref = image.platforms[arch]?.pullspec;
    if (!ref) {
        section.dataset.count = 'unavailable';
        status.textContent = image.error || 'Missing platform';
        return;
    }
    const code = section.querySelector('code');
    code.textContent = ref;
    section.querySelector('h3').append(copyButton(code, 'Copy ' + label + ' pullspec'));
    const url = new URL(page.dataset.packages, location.href);
    for (const [key, value] of Object.entries({arch, role, observed, digest: ref.split('@')[1]})) {
        url.searchParams.set(key, value);
    }
    const list = section.querySelector('.packages');
    list.setAttribute('aria-label', label);
    list.querySelector('table').setAttribute('aria-label', label);
    loadMetadata(status, url, ({packages: rpms}) => {
        const brew = new Map();
        function filter() {
            const terms = [input, localFilter].map(field => field.value.trim().toLowerCase()).filter(Boolean);
            const matches = rpms.filter(rpm => {
                const nevra = rpm.nevra.toLowerCase();
                return terms.every(term => nevra.includes(term));
            });
            status.textContent = (terms.length ? matches.length + ' of ' : '') + rpms.length + ' RPMs';
            section.dataset.count = matches.length;
            const counts = Array.from(pair.children, child => child.dataset.count ?? '…');
            pair.previousElementSibling.lastChild.textContent = 'Node ' + counts[0] + ' · Extensions ' + counts[1];
            const query = JSON.stringify(terms);
            if (!pair.parentElement.open || list.dataset.query === query) return;
            list.dataset.query = query;
            const rows = document.createDocumentFragment();
            for (const rpm of matches) {
                const row = element('tr');
                row.title = rpm.nevra;
                const evr = rpm.epoch + ':' + rpm.version + '-' + rpm.release;
                const record = brew.get(rpm.nevra);
                row.insertCell().append(record ? kernelLink(record, rpm.name) : rpm.name);
                for (const value of [rpm.epoch, rpm.version, rpm.release, evr]) row.insertCell().textContent = value;
                rows.append(row);
            }
            list.querySelector('tbody').replaceChildren(rows);
            const empty = list.querySelector('p');
            empty.hidden = matches.length > 0;
            if (!rpms.length && role === 'extensions') empty.textContent = 'Empty extensions manifest';
            list.hidden = false;
            list.scrollTop = 0;
        }
        localFilter.disabled = false;
        localFilter.addEventListener('input', filter);
        filters.push(filter);
        pair.parentElement.addEventListener('toggle', filter);
        filter();
        const pending = image.platforms[arch].pendingCell;
        const kernelRpms = rpms.filter(rpm => rpm.name.startsWith('kernel'));
        updatePendingCell(pending, kernelRpms);
        if (kernelRpms.length) {
            const progress = element('div');
            status.after(progress);
            loadBrew(progress, url, kernels => {
                for (const rpm of kernels) brew.set(rpm.nevra, rpm);
                updatePendingCell(pending, kernels);
                for (const row of list.querySelectorAll('tbody tr')) {
                    const record = brew.get(row.title);
                    if (record) row.cells[0].replaceChildren(kernelLink(record, record.name));
                }
                progress.remove();
            });
        }
    });
}

function renderLabels(images, field, format, key = field) {
    const values = new Map();
    const missing = [];
    for (const [role, image] of Object.entries(images)) {
        for (const [arch, platform] of Object.entries(image.platforms)) {
            const label = Object.keys(images).length > 1 ? roles[role] + ' · ' + arch : arch;
            const value = platform[field];
            if (typeof value !== 'string' || !value || (field === 'commit' && !/^[a-f0-9]{40}$/i.test(value))) {
                missing.push(label);
                continue;
            }
            if (!values.has(value)) values.set(value, []);
            values.get(value).push(label);
        }
    }
    const cell = document.querySelector(`#source-commits [data-field="${key}"] td`);
    cell.replaceChildren();
    if (!values.size) {
        cell.append(element('span', 'Unavailable', 'muted'));
        return;
    }
    if (values.size > 1) cell.append(element('strong', 'Varies by image or architecture', 'warning'));
    for (const [value, platforms] of values) {
        const line = element('div');
        line.append(format(value));
        if (values.size > 1) line.append(element('span', ' — ' + platforms.join(', '), 'muted'));
        cell.append(line);
    }
    if (missing.length) cell.append(element('div', 'Unavailable for ' + missing.join(', '), 'muted'));
}

function renderSources({images, from_art, stream}) {
    renderLabels(images, 'commit', sha => {
        const link = external('openshift/os@' + sha.slice(0, 12), 'https://github.com/openshift/os/commit/' + sha);
        link.title = sha;
        return link;
    });
    const node = {node: images.node};
    renderLabels(node, 'base_os_build', value => element('code', value));
    renderLabels(node, 'base_config_revision', sha => {
        const revision = element('span');
        revision.append(external('coreos/rhel-coreos-config', 'https://github.com/coreos/rhel-coreos-config'),
            element('code', '@' + sha.slice(0, 12)));
        revision.title = 'Image vcs-ref · ' + sha;
        return revision;
    });
    for (const role of Object.keys(roles)) {
        const key = role + '_nvr';
        const row = document.querySelector(`#source-commits [data-field="${key}"]`);
        row.hidden = !from_art;
        if (from_art) renderLabels({[role]: images[role]}, 'art_nvr', nvr => artBuildLink(nvr, stream), key);
    }
}

function artBuildLink(nvr, stream) {
    const url = new URL('https://art-build-history-art-build-history.apps.artc2023.pc3z.p1.openshiftapps.com/search');
    url.searchParams.set('group', 'openshift-' + stream);
    url.searchParams.set('nvr', nvr);
    url.searchParams.set('outcome', 'success');
    return external(nvr, url.href);
}

function renderImages(data) {
    renderSources(data);
    for (const [role, image] of Object.entries(data.images)) {
        const value = document.getElementById(role).querySelector('.manifest-value');
        const code = value.querySelector('code');
        code.textContent = image.manifest || image.error;
        code.classList.remove('muted');
        if (image.manifest) value.append(copyButton(code, 'Copy ' + roles[role] + ' manifest'));
    }
    renderMatrix(data, true);
    const inventories = document.querySelector('#inventories');
    for (const arch of data.arches) {
        const section = element('details', '', 'platform');
        const summary = element('summary');
        summary.append(element('strong', arch), element('span', '', 'muted'));
        const pair = element('div', '', 'pair');
        section.open = !inventories.childElementCount;
        section.append(summary, pair);
        inventories.append(section);
        for (const [role, image] of Object.entries(data.images)) inventory(pair, arch, role, image, data.observed);
    }
    report.searchParams.set('observed', data.observed);
    if (location.hash === '#node' || location.hash === '#extensions') {
        document.querySelector(location.hash).scrollIntoView({block: 'nearest'});
    }
    loadMetadata(document.querySelector('#report-progress'), report, result => {
        checks.replaceChildren();
        renderChecks(checks, result);
        renderMatrix(result);
        if (location.hash === '#split') checks.scrollIntoView();
    });
}

function renderChanges(result) {
    const title = element('div', '', 'report-links');
    const close = element('button', 'Close', 'copy-button');
    close.onclick = () => {
        changes.replaceChildren();
        const url = new URL(location.href);
        url.searchParams.delete('compare');
        history.replaceState(null, '', url);
    };
    title.append(element('strong', result.changes.length + ' RPM changes since ' + result.compare), close);
    changes.append(title);
    if (result.unavailable.length) changes.append(element('p', 'Skipped · ' + result.unavailable.join(', '), 'warning'));
    if (!result.changes.length) return;
    const list = element('div', '', 'packages');
    changes.append(list);
    const body = table(list, ['Image', 'Architecture', 'Change', 'RPM', 'Before', 'After']);
    for (const rpm of result.changes) {
        const row = body.insertRow();
        for (const value of [rpm.role, rpm.arch, rpm.change, rpm.name + '.' + rpm.rpm_arch,
            rpm.before.join(', ') || '—', rpm.after.join(', ') || '—']) row.insertCell().textContent = value;
    }
}

compare.addEventListener('submit', async event => {
    event.preventDefault();
    const url = new URL(report);
    url.searchParams.set('compare', baseline.value);
    const share = new URL(location.href);
    share.searchParams.set('compare', baseline.value);
    history.replaceState(null, '', share);
    compare.querySelector('button').disabled = true;
    await loadMetadata(changes, url, renderChanges);
    compare.querySelector('button').disabled = false;
});

input.addEventListener('input', () => filters.forEach(filter => filter()));
const imagesURL = new URL(report);
imagesURL.searchParams.set('view', 'images');
async function showCachedSummary() {
    const progress = document.querySelector('#report-progress');
    if (!page.dataset.summary) return;
    try {
        const response = await fetch(page.dataset.summary, {cache: 'no-store', signal: AbortSignal.timeout(3000)});
        if (!response.ok) return;
        const {preview} = await response.json();
        if (!preview || !progress.isConnected) return;
        const line = element('div', '', 'report-links');
        if (preview.labels?.length) {
            for (const label of preview.labels) line.append(element('span', label, 'warning'));
        } else {
            line.append(element('span', preview.verdict, 'success'));
        }
        progress.before(line);
        progress.dataset.loading = 'Checking DTK compatibility and Brew availability…';
    } catch {
        // The independent full report still runs when Redis is unavailable.
    }
}

showCachedSummary();
loadMetadata(document.querySelector('#image-progress'), imagesURL, renderImages);
loadMetadata(baseline, page.dataset.timeline, ({builds}) => {
    const current = builds.find(build => build.id === page.dataset.id);
    if (!current) return;
    const others = builds.filter(build => build.id !== current.id);
    for (const build of others) baseline.add(new Option(build.id, build.id));
    if (!others.length) {
        baseline.add(new Option('No other builds'));
        return;
    }
    baseline.value = (others.find(b => b.time < current.time && b.rhel === current.rhel) || others[0]).id;
    baseline.disabled = compare.querySelector('button').disabled = false;
    const requested = new URL(location.href).searchParams.get('compare');
    if (requested) {
        if (!others.some(build => build.id === requested)) {
            changes.textContent = 'Comparison build unavailable. Choose another build.';
            return;
        }
        baseline.value = requested;
        compare.requestSubmit();
    }
});
