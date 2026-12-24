'use strict';

const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

async function loadMetadata(cell, endpoint, render, retry = false) {
    const url = new URL(endpoint, location.href);
    if (retry) url.searchParams.set('retry', '1');
    const loading = cell.dataset.loading;
    cell.textContent = loading || 'Loading…';
    try {
        // Allow 12 minutes of extraction attempts plus queue and evidence time.
        const deadline = Date.now() + 15 * 60 * 1000;
        for (let attempt = 0; Date.now() < deadline && cell.isConnected; attempt++) {
            const response = await fetch(url, {cache: 'no-store', signal: AbortSignal.timeout(15000)});
            const result = await response.json();
            if (response.status === 202 || response.status === 429) {
                if (response.status === 202) url.searchParams.delete('retry');
                cell.textContent = loading || (result.state === 'running' ? 'Loading…' : 'Queued…');
                await delay(Math.min(1000 * (attempt + 1), 5000));
                continue;
            }
            if (!response.ok) {
                cell.textContent = result.error;
                if (response.status === 409 || response.status === 404) return;
                break;
            }
            cell.replaceChildren();
            render(result);
            return;
        }
        if (!cell.isConnected) return;
        if (cell.textContent.endsWith('…')) cell.textContent = 'Lookup timed out';
    } catch {
        cell.textContent = 'Lookup unavailable';
    }
    const button = document.createElement('button');
    button.textContent = 'Retry';
    button.className = 'copy-button';
    button.addEventListener('click', () => loadMetadata(cell, endpoint, render, true), {once: true});
    cell.append(' ', button);
}

function copyButton(code, label) {
    const copy = document.createElement('button');
    copy.className = 'copy-button';
    copy.textContent = 'Copy';
    copy.setAttribute('aria-label', label);
    copy.addEventListener('click', async () => {
        try {
            await navigator.clipboard.writeText(code.textContent);
            copy.classList.add('copied');
            copy.textContent = 'Copied';
        } catch {
            window.getSelection().selectAllChildren(code);
            copy.textContent = 'Copy manually';
        }
        setTimeout(() => {
            copy.classList.remove('copied');
            copy.textContent = 'Copy';
        }, 2500);
    });
    return copy;
}
