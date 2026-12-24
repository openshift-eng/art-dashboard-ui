'use strict';

const inventories = document.querySelector('#inventories');
const filter = document.querySelector('#filter');
const template = document.querySelector('#platform');
const loaded = new Map();
const role = inventories.dataset.role;

function renderRows(body, packages) {
    const rows = document.createDocumentFragment();
    for (const rpm of packages) {
        const row = document.createElement('tr');
        row.title = rpm.nevra;
        const evr = `${rpm.epoch}:${rpm.version}-${rpm.release}`;
        for (const value of [rpm.name, rpm.epoch, rpm.version, rpm.release, evr]) {
            row.insertCell().textContent = value;
        }
        rows.append(row);
    }
    body.replaceChildren(rows);
}

function showPackages(packages, section) {
    const query = filter.value.trim().toLowerCase();
    const matches = query ? packages.filter(rpm => rpm.nevra.toLowerCase().includes(query)) : packages;
    section.querySelector('[role=status]').textContent = query
        ? `${matches.length} of ${packages.length} RPMs`
        : `${packages.length} RPMs`;
    if (!section.open) return;

    const list = section.querySelector('.packages');
    if (list.dataset.query === query) return;
    renderRows(list.querySelector('tbody'), matches);
    list.dataset.query = query;
    const empty = list.querySelector('p');
    empty.hidden = matches.length !== 0;
    if (!packages.length && role === 'extensions') empty.textContent = 'Empty extensions manifest';
    list.hidden = false;
    list.scrollTop = 0;
}

filter.addEventListener('input', () => loaded.forEach(showPackages));

function loadPlatform(arch, ref, open) {
    const section = template.content.firstElementChild.cloneNode(true);
    section.querySelector('strong').textContent = arch;
    section.open = open;
    inventories.append(section);
    const status = section.querySelector('[role=status]');
    if (!ref) {
        status.textContent = 'Missing platform';
        section.querySelector('.pullspec').textContent = `No ${role} image was published for this architecture.`;
        return;
    }
    section.querySelector('.pullspec').textContent = ref;
    const label = `${role === 'node' ? 'Installed' : 'Extension'} RPMs for ${arch}`;
    section.querySelector('.packages').setAttribute('aria-label', label);
    section.querySelector('table').setAttribute('aria-label', label);
    const url = new URL(inventories.dataset.packages, location.href);
    url.searchParams.set('arch', arch);
    url.searchParams.set('digest', ref.split('@')[1]);
    loadMetadata(status, url, result => {
        loaded.set(section, result.packages);
        showPackages(result.packages, section);
        section.addEventListener('toggle', () => {
            if (section.open) showPackages(result.packages, section);
        });
    });
}

const manifest = document.querySelector('#manifest');
manifest.append(copyButton(manifest.querySelector('code'), 'Copy multi-arch manifest pullspec'));

loadMetadata(inventories, inventories.dataset.pullspecs, result => {
    const first = Object.keys(result.pullspecs).find(arch => result.pullspecs[arch]);
    for (const [arch, ref] of Object.entries(result.pullspecs)) loadPlatform(arch, ref, arch === first);
});
