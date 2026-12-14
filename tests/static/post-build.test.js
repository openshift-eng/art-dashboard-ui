const fs = require('fs');
const path = require('path');
const vm = require('vm');

const script = fs.readFileSync(path.resolve(__dirname, '../../static/js/index.js'), 'utf8');
const template = fs.readFileSync(path.resolve(__dirname, '../../templates/index.html'), 'utf8');

describe('Post-build pipeline status', () => {
    let page;
    const build = {
        name: 'rhcos-node-image', nvr: 'rhcos-node-image-5.1-1', record_id: 'record',
        outcome: 'success', type: 'image', group: 'openshift-5.1',
        time: 'December 14, 2026, 08:29:23 AM',
        'pipeline URL': 'https://konflux.example/build',
        ec_pipeline_url: 'https://konflux.example/its',
        release_pipeline_url: 'https://konflux.example/release',
        post_build_pipeline_url: 'https://jenkins.example/post-build/1'
    };

    beforeEach(() => {
        document.body.innerHTML = template;
        jest.spyOn(document, 'addEventListener').mockImplementation(() => {});
        page = vm.createContext({ document, window, localStorage, console, URLSearchParams });
        vm.runInContext(script, page);
    });

    afterEach(() => jest.restoreAllMocks());

    test.each(['success', 'Success'])('%s shows the successful post-build link after release', outcome => {
        const row = page.createRow({ ...build, outcome });
        const icons = [...row.querySelectorAll('[data-column="plrs"] a')];
        expect(icons.map(icon => icon.title)).toEqual([
            'Build succeeded', 'ITS checks passed', 'Release succeeded', 'Post-Build succeeded'
        ]);
        expect(icons.at(-1).getAttribute('href')).toBe(build.post_build_pipeline_url);
        expect(icons.at(-1).textContent).toBe('🟢');
    });

    test.each(['post_build_error', 'PostBuildError'])('%s preserves completed ITS and release', outcome => {
        const row = page.createRow({ ...build, outcome });
        expect([...row.querySelectorAll('[data-column="plrs"] a')].map(icon => icon.title)).toEqual([
            'Build succeeded', 'ITS checks passed', 'Release succeeded', 'Post-Build failed'
        ]);
    });

    test.each(['its_error', 'release_error'])('%s leaves post-build unrun', outcome => {
        const row = page.createRow({ ...build, outcome });
        expect(row.querySelector('[title="Post-Build succeeded"]')).toBeNull();
        expect(row.querySelector('[title="Post-Build did not run (earlier stage failed)"]').tagName).toBe('SPAN');
    });

    test('accepts the original recorded pipeline field', () => {
        const row = page.createRow({ ...build, post_build_pipeline_url: '', post_build_pipeline: build.post_build_pipeline_url });
        expect(row.querySelector('[title="Post-Build succeeded"]').getAttribute('href')).toBe(build.post_build_pipeline_url);
    });

    test('does not invent post-build success for a deferred callback', () => {
        const row = page.createRow({ ...build, post_build_pipeline_url: '' });
        expect(row.querySelector('[title="Post-Build succeeded"]')).toBeNull();
    });
});
