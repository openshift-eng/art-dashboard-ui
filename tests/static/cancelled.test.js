const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { setImmediate } = require('timers');
const { URLSearchParams } = require('url');

const root = path.resolve(__dirname, '../..');
const script = fs.readFileSync(path.join(root, 'static/js/index.js'), 'utf8');
const template = fs.readFileSync(path.join(root, 'templates/index.html'), 'utf8');

describe('Build history outcomes', () => {
    let page;
    let initialize;

    const canceled = {
        name: 'stream-coreos', nvr: 'stream-coreos-1-1', record_id: 'canceled-record',
        outcome: 'cancelled', type: 'image', assembly: 'stream', group: 'okd-5.1',
        engine: 'konflux', time: 'December 01, 2026, 11:00:00 AM',
        'pipeline URL': 'https://konflux.example/pipelineruns/canceled'
    };

    beforeEach(() => {
        // Run the production script against the actual page elements, without a server.
        document.body.innerHTML = template;
        document.body.dataset.isSearchPage = 'false';
        window.history.replaceState({}, '', '/');
        localStorage.clear();
        // Initialize single-select values explicitly after jsdom parses the template.
        document.getElementById('engine').value = 'konflux';
        document.getElementById('hermetic').value = 'both';
        delete window.initialResults;
        const listen = document.addEventListener.bind(document);
        jest.spyOn(document, 'addEventListener').mockImplementation((event, handler, options) => {
            if (event === 'DOMContentLoaded') initialize = handler;
            else listen(event, handler, options);
        });
        page = vm.createContext({
            window, document, localStorage, console, URLSearchParams, FormData,
            setTimeout, clearTimeout, Event,
            fetch: jest.fn(async url => ({
                ok: true,
                json: async () => url.startsWith('/search')
                    ? { builds: [canceled, { ...canceled, outcome: 'pending' }], warnings: [] }
                    : []
            })),
            flatpickr: jest.fn(() => ({ config: { onOpen: [] }, setDate: jest.fn() }))
        });
        vm.runInContext(script, page);
    });

    afterEach(() => {
        jest.restoreAllMocks();
    });

    test.each(['AJAX', 'server-rendered'])('%s results can narrow and restore fetched outcomes without fetching again', async mode => {
        const builds = ['success', 'build_error', 'pending'].map((outcome, index) => ({
            ...canceled, outcome, nvr: `component-${index}-1`, record_id: `record-${index}`
        }));
        const query = 'outcome=Success&outcome=Failure&outcome=Pending';
        window.history.replaceState({}, '', `/?${query}`);
        if (mode === 'server-rendered') {
            document.body.dataset.isSearchPage = 'true';
            window.initialResults = builds;
        } else {
            page.fetch.mockImplementation(async url => ({
                ok: true,
                json: async () => url.startsWith('/search') ? { builds, warnings: [] } : []
            }));
        }
        initialize();
        await new Promise(setImmediate);
        expect(document.querySelectorAll('#resultsTable td[data-column="nvr"]')).toHaveLength(3);
        const requests = page.fetch.mock.calls.length;
        const filter = document.getElementById('filterButton');

        document.getElementById('outcome-success').click();
        document.getElementById('outcome-pending').click();
        page.updateFilterPreview();
        expect(filter.style.display).toBe('inline-block');
        expect(filter.textContent.trim()).toBe('Filter view');
        const preview = document.getElementById('filterPreview');
        expect(preview.style.display).toBe('inline');
        expect(preview.textContent).toContain('1 results');

        filter.click();
        await new Promise(setImmediate);
        expect(document.querySelectorAll('#resultsTable td[data-column="nvr"]')).toHaveLength(1);
        expect(document.querySelector('#resultsTable td[data-column="nvr"]').textContent).toBe('component-1-1');
        expect(page.fetch).toHaveBeenCalledTimes(requests);

        document.getElementById('outcome-success').click();
        document.getElementById('outcome-pending').click();
        expect(filter.textContent.trim()).toBe('Filter view');
        filter.click();
        await new Promise(setImmediate);
        expect(document.querySelectorAll('#resultsTable td[data-column="nvr"]')).toHaveLength(3);
        expect(page.fetch).toHaveBeenCalledTimes(requests);

        // With no outcomes selected, filtering matches all outcomes, including unfetched ones.
        page.getOutcomeCheckboxes().forEach(checkbox => { checkbox.checked = false; });
        page.updateFilterButtonVisibility();
        page.updateFilterPreview();
        expect(filter.textContent.trim()).toBe('Fetch from DB');
        expect(preview.style.display).toBe('none');
    });

    test.each(['', 'outcome=Success&outcome=Failure&outcome=Cancelled&outcome=Pending'])('all-outcome cache (%s) covers any selection', query => {
        window.history.replaceState({}, '', `/search?${query}`);
        document.body.dataset.isSearchPage = 'true';
        window.initialResults = [canceled];
        initialize();

        for (const selection of [[], ['Failure'], ['Cancelled', 'Pending']]) {
            page.getOutcomeCheckboxes().forEach(checkbox => {
                checkbox.checked = selection.includes(checkbox.value);
            });
            page.updateFilterButtonVisibility();
            expect(document.getElementById('filterButton').textContent.trim()).toBe('Filter view');
            document.getElementById('filterButton').click();
        }
        expect(page.fetch.mock.calls.some(([url]) => url.startsWith('/search'))).toBe(false);
    });

    test.each(['cancelled', 'Cancelled'])('%s has its own outcome filter and icon', outcome => {
        expect(page.outcomeMatchesSelection(outcome, ['Cancelled'])).toBe(true);
        expect(page.outcomeMatchesSelection(outcome, ['Success', 'Failure', 'Pending'])).toBe(false);
        expect(page.outcomeMatchesSelection(outcome, [])).toBe(true);
        expect(page.matchesFilters({ ...canceled, outcome }, new URLSearchParams('outcome=Cancelled'))).toBe(true);

        const row = page.createRow({ ...canceled, outcome });
        expect(row.querySelector('[data-column="outcome"] [aria-label="Canceled"]')).not.toBeNull();
        expect(row.querySelector('[title="Build canceled"]').getAttribute('href')).toBe(canceled['pipeline URL']);
        expect(row.querySelector('[title="ITS not run"]')).not.toBeNull();
        expect(row.querySelector('[title="Release not run"]')).not.toBeNull();
        const details = new URL(row.querySelector('[title="Build details"]').href);
        expect(details.searchParams.get('outcome')).toBe(outcome);
        expect(details.searchParams.get('record_id')).toBe(canceled.record_id);
        expect(details.searchParams.get('group')).toBe(canceled.group);
    });

    test.each(['cancelled', 'Cancelled'])('%s replaces pending rows and preserves retries', outcome => {
        const terminal = { ...canceled, outcome };
        const pending = { ...canceled, outcome: 'pending', record_id: 'pending-record' };
        const retry = { ...canceled, outcome: 'success', record_id: 'retry-record' };
        const unrelated = { ...pending, nvr: 'another-build-1-1' };
        expect(page.filterDuplicatePending([pending, terminal, unrelated])).toEqual([terminal, unrelated]);
        expect(page.filterDuplicatePending([pending, terminal, retry])).toEqual([terminal, retry]);
    });

    test('outcome sorting groups cancellations between failures and pending builds', () => {
        const outcomes = ['success', 'cancelled', 'pending', 'build_error', 'Cancelled'];
        const builds = outcomes.map(outcome => ({ ...canceled, outcome }));
        expect(page.sortResults(builds, 'outcome', 'asc').map(build => build.outcome)).toEqual([
            'build_error', 'cancelled', 'Cancelled', 'pending', 'success'
        ]);
        expect(page.sortResults(builds, 'outcome', 'desc').map(build => build.outcome)).toEqual([
            'success', 'pending', 'cancelled', 'Cancelled', 'build_error'
        ]);
    });

    test.each(['Cancelled', 'cancelled'])('shared URL restores %s and fetches canceled builds', async outcome => {
        window.history.replaceState({}, '', `/?outcome=${outcome}&dateRange=2026-12-01`);
        initialize();
        await new Promise(setImmediate);

        expect(document.getElementById('outcome-cancelled').checked).toBe(true);
        expect(document.getElementById('outcome-success').checked).toBe(false);
        expect(document.querySelector('#outcome-display .multiselect-text').textContent).toBe('🚫 Canceled');
        expect(document.querySelectorAll('#resultsTable tbody tr')).toHaveLength(1);
        expect(document.querySelector('#resultsTable [aria-label="Canceled"]')).not.toBeNull();
        const search = page.fetch.mock.calls.find(([url]) => url.startsWith('/search'))[0];
        expect(new URLSearchParams(search.split('?')[1]).get('outcome')).toBe('Cancelled');
        expect(new URLSearchParams(window.location.search).get('outcome')).toBe(outcome);

        const requests = page.fetch.mock.calls.length;
        document.getElementById('outcome-cancelled').checked = false;
        document.getElementById('outcome-pending').checked = true;
        page.filterResults();
        await new Promise(setImmediate);
        expect(document.querySelectorAll('#resultsTable td[data-column="nvr"]')).toHaveLength(0);
        expect(page.fetch).toHaveBeenCalledTimes(requests + 1);
        const pendingSearch = page.fetch.mock.calls.at(-1)[0];
        expect(new URLSearchParams(pendingSearch.split('?')[1]).get('outcome')).toBe('Pending');
    });

    test('server-rendered results apply the cancellation filter and reset to default', () => {
        window.history.replaceState({}, '', '/search?outcome=Cancelled');
        document.body.dataset.isSearchPage = 'true';
        window.initialResults = [canceled, { ...canceled, outcome: 'pending' }, { ...canceled, outcome: 'success' }];
        initialize();
        expect(document.querySelectorAll('#resultsTable tbody tr')).toHaveLength(1);
        expect(document.querySelector('#resultsTable [aria-label="Canceled"]')).not.toBeNull();
        expect(page.fetch.mock.calls.some(([url]) => url.startsWith('/search'))).toBe(false);

        document.querySelector('.sidebar-title a').click();
        expect(page.getSelectedOutcomes()).toEqual(['Success']);
        expect(document.getElementById('outcome-cancelled').checked).toBe(false);
    });

    test('All outcomes selects every option and updates the URL without fetching', async () => {
        window.history.replaceState({}, '', '/?group=okd*&outcome=Cancelled#builds');
        initialize();
        await new Promise(setImmediate);
        const requests = page.fetch.mock.calls.length;
        const all = document.getElementById('outcome-all');
        expect(all.checked).toBe(false);
        expect(all.indeterminate).toBe(true);

        all.click();
        const outcomes = ['Success', 'Failure', 'Cancelled', 'Pending'];
        expect(page.getSelectedOutcomes()).toEqual(outcomes);
        expect(all.checked).toBe(true);
        expect(all.indeterminate).toBe(false);
        expect(document.querySelector('#outcome-display .multiselect-text').textContent).toBe('All outcomes');
        const params = new URLSearchParams(window.location.search);
        expect(params.getAll('outcome')).toEqual(outcomes);
        expect(params.get('group')).toBe('okd*');
        expect(window.location.hash).toBe('#builds');
        expect(Array.from(new FormData(document.getElementById('searchForm')).getAll('outcome'))).toEqual(outcomes);
        expect(page.fetch).toHaveBeenCalledTimes(requests);

        document.getElementById('outcome-failure').click();
        expect(all.checked).toBe(false);
        expect(all.indeterminate).toBe(true);
        expect(new URLSearchParams(window.location.search).getAll('outcome')).toEqual(['Success', 'Cancelled', 'Pending']);
        document.getElementById('outcome-failure').click();
        expect(all.checked).toBe(true);
        expect(all.indeterminate).toBe(false);
    });

    test('shared All outcomes URL restores every checkbox and survives a search', async () => {
        const outcomes = ['Success', 'Failure', 'Cancelled', 'Pending'];
        window.history.replaceState({}, '', '/?' + outcomes.map(outcome => `outcome=${outcome}`).join('&'));
        initialize();
        await new Promise(setImmediate);
        expect(page.getSelectedOutcomes()).toEqual(outcomes);
        expect(document.getElementById('outcome-all').checked).toBe(true);
        expect(document.getElementById('outcome-all').indeterminate).toBe(false);
        expect(document.querySelector('#outcome-display .multiselect-text').textContent).toBe('All outcomes');

        document.getElementById('searchButton').click();
        await new Promise(setImmediate);
        expect(new URLSearchParams(window.location.search).getAll('outcome')).toEqual(outcomes);
        document.querySelector('.sidebar-title a').click();
        expect(page.getSelectedOutcomes()).toEqual(['Success']);
        expect(document.getElementById('outcome-all').checked).toBe(false);
        expect(document.getElementById('outcome-all').indeterminate).toBe(true);
        expect(window.location.search).toBe('');
    });
});
