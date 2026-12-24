'use strict';

function element(tag, text = '', className = '') {
    const item = document.createElement(tag);
    item.textContent = text;
    if (className) item.className = className;
    return item;
}

function external(text, url) {
    if (!url || !url.startsWith('https://')) return element('span', text);
    const link = element('a', text);
    link.href = url;
    link.target = '_blank';
    link.rel = 'noopener';
    return link;
}

function loadBrew(container, endpoint, render) {
    const url = new URL(endpoint);
    url.searchParams.set('brew', '1');
    const progress = element('span', '', 'muted');
    progress.dataset.loading = 'Checking Brew…';
    container.append(progress);
    loadMetadata(progress, url, data => {
        render(data.kernels);
        progress.remove();
    });
}

function kernelLink(rpm, label = rpm.nevra) {
    const status = rpm.brew.status;
    const search = 'https://brewweb.engineering.redhat.com/brew/search?type=rpm&match=glob&terms=' + encodeURIComponent(rpm.nvr + '.*');
    const item = external(label, rpm.brew.url || search);
    item.title = 'Brew · ' + status;
    if (status !== 'recorded') {
        item.append(element('span', ' · Brew ' + status, status === 'unknown' ? 'muted' : 'warning'));
    }
    return item;
}

function renderChecks(container, result) {
    const header = element('div', '', 'report-links');
    const blockers = result.issues.some(issue => issue.code);
    header.append(element('strong', result.payload, 'badge ' + (blockers ? 'danger' : '')));
    const gaps = Object.values(result.gap_seconds).filter(value => value !== null).map(Math.abs);
    if (gaps.length) {
        const max = Math.max(...gaps);
        header.append(element('span', `Node / extensions · max gap ${(max / 60).toFixed(1)} min`, max >= 1800 ? 'warning' : ''));
    }
    if (!result.issues.length && !result.unavailable.length) {
        header.append(element('span', 'No kernel split detected', 'success'));
    }
    container.append(header);
    const caveats = element('details', '', 'muted');
    caveats.append(element('summary', 'How gen-payload impact is estimated'),
        element('p', 'This estimate checks kernel consistency and explicit assembly pins. Inherited dependencies, applied permits and automatic DTK replacements can change the final decision.'));
    container.append(caveats);
    if (result.dtk_snapshot?.stale) {
        container.append(element('p', 'DTK snapshot is over 24 hours old. Newer builds may be missing.', 'warning'));
    }
    for (const issue of result.issues) {
        const row = element('div', '', 'finding');
        row.append(element('strong', issue.kind, issue.code ? 'danger' : 'warning'), ' · ', issue.detail);
        if (issue.code) row.append(element('div', issue.code + (issue.permittable ? ' · Permittable' : ' · Non-permittable'), 'muted'));
        container.append(row);
    }
    if (result.unavailable.length) {
        container.append(element('p', 'Incomplete checks · ' + result.unavailable.join(', '), 'warning'));
    }
    const missing = new Set();
    for (const image of Object.values(result.images)) {
        for (const platform of Object.values(image.platforms)) {
            for (const rpm of platform.kernels || []) {
                if (rpm.brew.status === 'not found') missing.add(rpm.nevra);
            }
        }
    }
    if (missing.size) container.append(element('p', 'Not found in Brew · ' + [...missing].join(', '), 'warning'));
    for (const dtk of result.dtks) {
        const line = element('div', '', 'evidence');
        line.append(element('strong', 'DTK · ' + dtk.target + (dtk.pinned ? ' · pinned' : ' · candidate by time')),
            external(dtk.nvr, dtk.url), element('code', dtk.kernels.join(' · ') || 'No kernel data'),
            element('span', 'Konflux snapshot ' + dtk.exported + ' UTC', 'muted'));
        container.append(line);
    }
    if (!result.dtks.length) {
        const reason = !result.dtk_configured ? 'No DTK kernel check configured for this RHEL version' :
            !result.dtk_snapshot?.exported ? 'Konflux DTK snapshot unavailable' : 'No matching DTK record in the snapshot';
        container.append(element('p', reason, 'muted'));
    }
    const links = element('div', '', 'report-links');
    for (const assembly of result.assemblies) {
        const label = 'Assembly ' + assembly.name + (assembly.complete ? '' : ' · partial pins');
        links.append(external(label, assembly.url));
        if (assembly.nightly) links.append(external('Basis ' + assembly.nightly + ' · ' + assembly.phase,
            'https://amd64.ocp.releases.ci.openshift.org/releasetag/' + encodeURIComponent(assembly.nightly)));
    }
    for (const nightly of result.nightlies) {
        const text = [nightly.name, nightly.phase, nightly.roles.join(' + ')].join(' · ');
        links.append(external(text, nightly.url));
    }
    if (!result.assemblies.length && !result.nightlies.length) {
        const partial = result.errors.some(source => ['Nightlies', 'Assemblies'].includes(source)) || result.nightly_coverage?.unavailable.length;
        links.append(element('span', partial ? 'No match in available assembly and nightly records' :
            'No matching assembly or recent x86_64 nightly found', 'muted'));
    }
    container.append(links);
    const errors = result.errors;
    if (errors.length) container.append(element('p', errors.join(', ') + ' unavailable', 'warning'));
}
