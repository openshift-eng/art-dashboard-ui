let cachedResults = [];
let lastDisplayedResults = []; // Track what was actually displayed from the last search
let allBranches = [];
let allSourceRepos = [];
let highlightedIndex = -1;
let lastSearchParamsKey = '';
let lastFetchedOutcomesKey = null;

// Sorting state
let currentSortColumn = null;
let currentSortDirection = null; // 'asc' or 'desc'
const SORT_STATE_KEY = 'tableSortState';

// Date picker instance
let datePickerInstance = null;

// Filter preview debounce timer
let filterPreviewTimer = null;

function buildParamsKey(params) {
    const entries = Array.from(params.entries()).sort(([aKey, aVal], [bKey, bVal]) => {
        if (aKey === bKey) return aVal.localeCompare(bVal);
        return aKey.localeCompare(bKey);
    });
    return entries.map(([key, value]) => `${key}=${value}`).join('&');
}

function outcomesKey(outcomes) {
    return [...outcomes].map(outcome => outcome.toLowerCase()).sort().join(',');
}

function outcomesNeedFetch(selectedOutcomes = getSelectedOutcomes()) {
    if (lastFetchedOutcomesKey === null) return true;
    // An unrestricted query already includes every outcome.
    if (lastFetchedOutcomesKey === '') return false;

    const fetchedOutcomes = new Set(lastFetchedOutcomesKey.split(','));
    // No selection means all outcomes, just as it does in matchesFilters().
    const requestedOutcomes = selectedOutcomes.length > 0
        ? selectedOutcomes
        : getOutcomeCheckboxes().map(getOutcomeValue);
    return requestedOutcomes.some(outcome => !fetchedOutcomes.has(outcome.toLowerCase()));
}

function getCurrentSearchParams() {
    const form = document.getElementById("searchForm");
    return new URLSearchParams(new FormData(form));
}

function updateFilterButtonVisibility() {
    const filterButton = document.getElementById("filterButton");
    if (!filterButton) return;
    const needsFetch = outcomesNeedFetch();
    filterButton.innerHTML = needsFetch
        ? '<i class="fas fa-search" aria-hidden="true"></i> Fetch from DB'
        : '<i class="fas fa-filter" aria-hidden="true"></i> Filter view';
    filterButton.title = needsFetch
        ? 'Fetch builds for the selected outcomes from the database'
        : 'Applies updated search criteria to current results without a new database fetch';
    if (!cachedResults || cachedResults.length === 0) {
        filterButton.style.display = "none";
        return;
    }
    if (filterButton.dataset.visible === 'true') {
        filterButton.style.display = "inline-block";
        return;
    }
    const currentKey = buildParamsKey(getCurrentSearchParams());
    if (currentKey !== lastSearchParamsKey) {
        filterButton.dataset.visible = 'true';
        filterButton.style.display = "inline-block";
    } else {
        filterButton.style.display = "none";
    }
}

/**
 * Loads sort state from localStorage.
 */
function loadSortState() {
    const saved = localStorage.getItem(SORT_STATE_KEY);
    if (saved) {
        try {
            const state = JSON.parse(saved);
            currentSortColumn = state.column;
            currentSortDirection = state.direction;
        } catch (e) {
            console.error('Error loading sort state:', e);
        }
    }
}

/**
 * Saves sort state to localStorage.
 */
function saveSortState() {
    if (currentSortColumn && currentSortDirection) {
        localStorage.setItem(SORT_STATE_KEY, JSON.stringify({
            column: currentSortColumn,
            direction: currentSortDirection
        }));
    }
}

/**
 * Updates the visual indicators on table headers to show current sort state.
 */
function updateSortIndicators() {
    document.querySelectorAll('th.sortable').forEach(th => {
        th.classList.remove('sort-asc', 'sort-desc');
        const column = th.dataset.column;
        if (column === currentSortColumn) {
            th.classList.add(`sort-${currentSortDirection}`);
        }
    });
}

/**
 * Sorts results based on the specified column.
 */
function sortResults(results, column, direction) {
    const sorted = [...results]; // Create a copy to avoid mutating original

    sorted.sort((a, b) => {
        let aVal, bVal;

        // Get values based on column
        switch (column) {
            case 'name':
                aVal = a.name || '';
                bVal = b.name || '';
                break;
            case 'outcome':
                // Sort errors first, then canceled, pending, and successful builds.
                const outcomeOrder = {
                    'BuildError': 0,
                    'PostBuildError': 1,
                    'ItsError': 2,
                    'ReleaseError': 3,
                    'Cancelled': 4,
                    'Pending': 5,
                    'Success': 6,
                    // snake_case and legacy values
                    'build_error': 0,
                    'post_build_error': 1,
                    'its_error': 2,
                    'release_error': 3,
                    'cancelled': 4,
                    'failure': 0,
                    'pending': 5,
                    'success': 6
                };
                aVal = outcomeOrder[a.outcome] ?? 7;
                bVal = outcomeOrder[b.outcome] ?? 7;
                break;
            case 'type':
                // Sort order: image, bundle, fbc
                const typeOrder = {
                    'image': 0,
                    'bundle': 1,
                    'fbc': 2
                };
                aVal = typeOrder[a.type] ?? 3;
                bVal = typeOrder[b.type] ?? 3;
                break;
            case 'nvr':
                aVal = a.nvr || '';
                bVal = b.nvr || '';
                break;
            case 'source':
                aVal = a.source || '';
                bVal = b.source || '';
                break;
            case 'assembly':
                aVal = a.assembly || '';
                bVal = b.assembly || '';
                break;
            case 'group':
                aVal = a.group || '';
                bVal = b.group || '';
                break;
            case 'time':
                // Use start_time for sorting (already in Date format from backend)
                aVal = a.start_time ? new Date(a.start_time).getTime() : 0;
                bVal = b.start_time ? new Date(b.start_time).getTime() : 0;
                break;
            case 'plrs':
                // Sort by presence of pipeline URLs (more URLs = higher priority)
                const countPipelines = (r) => {
                    let count = 0;
                    if (r['pipeline URL']) count++;
                    if (r['post_build_pipeline_url']) count++;
                    if (r['ec_pipeline_url']) count++;
                    if (r['release_pipeline_url']) count++;
                    return count;
                };
                aVal = countPipelines(a);
                bVal = countPipelines(b);
                break;
            default:
                return 0;
        }

        // Compare values
        let comparison = 0;
        if (typeof aVal === 'number' && typeof bVal === 'number') {
            comparison = aVal - bVal;
        } else {
            const aStr = String(aVal).toLowerCase();
            const bStr = String(bVal).toLowerCase();
            comparison = aStr.localeCompare(bStr);
        }

        // Apply direction
        return direction === 'asc' ? comparison : -comparison;
    });

    return sorted;
}

/**
 * Handles clicking on a sortable column header.
 */
function handleColumnSort(column) {
    // Toggle direction if clicking the same column, otherwise default to ascending
    if (currentSortColumn === column) {
        currentSortDirection = currentSortDirection === 'asc' ? 'desc' : 'asc';
    } else {
        currentSortColumn = column;
        currentSortDirection = 'asc';
    }

    saveSortState();
    updateSortIndicators();

    // Re-display results with new sort
    const form = document.getElementById("searchForm");
    const formData = new FormData(form);

    // Clear lastDisplayedResults so status bar shows counts relative to deduplicated cache
    lastDisplayedResults = [];

    // Deduplicate raw cached results first, then apply filters
    const deduplicated = filterDuplicatePending(cachedResults);
    const filteredResults = deduplicated.filter(result => matchesFilters(result, formData));
    displayResults(filteredResults);
}

/**
 * Sets up click handlers for sortable column headers.
 */
function setupColumnSorting() {
    document.querySelectorAll('th.sortable').forEach(th => {
        th.addEventListener('click', () => {
            const column = th.dataset.column;
            handleColumnSort(column);
        });
    });
}

/**
 * Calculates date range based on preset.
 */
function getDateRangeForPreset(preset) {
    const endDate = new Date();
    const startDate = new Date();

    switch (preset) {
        case '24h':
            startDate.setDate(endDate.getDate() - 1);
            break;
        case '7d':
            startDate.setDate(endDate.getDate() - 7);
            break;
        case '30d':
            startDate.setDate(endDate.getDate() - 30);
            break;
        case 'custom':
            return null; // Let user choose
        default:
            return null;
    }

    return [startDate, endDate];
}

/**
 * Updates the active state of date preset buttons.
 */
function updateDatePresetButtons(activePreset) {
    document.querySelectorAll('.date-preset-btn').forEach(btn => {
        btn.classList.remove('active');
        if (btn.dataset.preset === activePreset) {
            btn.classList.add('active');
        }
    });
}

/**
 * Handles clicking on a date preset button.
 */
function handleDatePreset(preset) {
    updateDatePresetButtons(preset);

    if (preset === 'custom') {
        // Just mark as custom, let user interact with date picker
        return;
    }

    const dateRange = getDateRangeForPreset(preset);
    if (dateRange && datePickerInstance) {
        datePickerInstance.setDate(dateRange);
    }
}

/**
 * Sets up date preset button handlers.
 */
function setupDatePresets() {
    document.querySelectorAll('.date-preset-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            const preset = btn.dataset.preset;
            handleDatePreset(preset);
        });
    });

    // When user manually opens date picker, mark as "Custom"
    if (datePickerInstance) {
        datePickerInstance.config.onOpen.push(() => {
            updateDatePresetButtons('custom');
        });
    }
}

document.getElementById("toggleButton").addEventListener("click", function() {
    const sidebar = document.getElementById("sidebar");
    sidebar.classList.toggle("collapsed");
    this.innerHTML = sidebar.classList.contains("collapsed") ? "❯" : "❮";
    this.setAttribute("aria-expanded", String(!sidebar.classList.contains("collapsed")));
});

// Multi-select dropdown functionality
const multiSelectState = {};

function getOutcomeValue(checkbox) {
    return checkbox.dataset.value || checkbox.value;
}

// Get outcome checkboxes by their specific IDs to avoid browser auto-fill corruption
function getOutcomeCheckboxes() {
    return [
        document.getElementById('outcome-success'),
        document.getElementById('outcome-failure'),
        document.getElementById('outcome-cancelled'),
        document.getElementById('outcome-pending')
    ].filter(cb => cb !== null);
}

function normalizeOutcomeCheckboxValues() {
    const success = document.getElementById('outcome-success');
    const failure = document.getElementById('outcome-failure');
    const cancelled = document.getElementById('outcome-cancelled');
    const pending = document.getElementById('outcome-pending');

    if (success) success.value = success.dataset.value || 'Success';
    if (failure) failure.value = failure.dataset.value || 'Failure';
    if (cancelled) cancelled.value = cancelled.dataset.value || 'Cancelled';
    if (pending) pending.value = pending.dataset.value || 'Pending';
}

// Standalone function to update outcome display text based on current checkbox state
function updateOutcomeDisplay() {
    const display = document.getElementById('outcome-display');
    if (!display) return;

    const checkboxes = getOutcomeCheckboxes();
    const selected = checkboxes.filter(cb => cb.checked);
    const allOutcomes = document.getElementById('outcome-all');
    if (allOutcomes) {
        allOutcomes.checked = selected.length === checkboxes.length;
        allOutcomes.indeterminate = selected.length > 0 && selected.length < checkboxes.length;
    }

    const textSpan = display.querySelector('.multiselect-text');
    if (selected.length === 0) {
        textSpan.textContent = 'Select outcomes...';
    } else if (selected.length === checkboxes.length) {
        textSpan.textContent = 'All outcomes';
    } else {
        textSpan.replaceChildren();
        selected.forEach((checkbox, index) => {
            if (index > 0) textSpan.append(', ');
            // Reuse option labels so the selected display preserves icon styling.
            const label = checkbox.closest('label').querySelector('span');
            textSpan.append(label.cloneNode(true));
        });
    }
}

function updateBuildTypeDisplay() {
    const display = document.getElementById('buildtype-display');
    if (!display) return;

    const checkboxes = document.querySelectorAll('input[name="buildtype"]');
    const selected = Array.from(checkboxes)
        .filter(cb => cb.checked)
        .map(cb => cb.value.charAt(0).toUpperCase() + cb.value.slice(1)); // Capitalize first letter

    const textSpan = display.querySelector('.multiselect-text');
    if (selected.length === 0) {
        textSpan.textContent = 'Select types...';
    } else if (selected.length === checkboxes.length) {
        textSpan.textContent = 'All types';
    } else {
        textSpan.textContent = selected.join(', ');
    }
}

function setupMultiSelect(containerId, displayId, dropdownId, updateDisplayFunc = null, getCheckboxesFunc = null) {
    const container = document.getElementById(containerId);
    const display = document.getElementById(displayId);
    const dropdown = document.getElementById(dropdownId);

    // Determine which update function to use
    const updateDisplay = updateDisplayFunc || updateOutcomeDisplay;
    const getCheckboxes = getCheckboxesFunc || getOutcomeCheckboxes;

    // Only add event listeners once
    if (!multiSelectState[containerId]) {
        multiSelectState[containerId] = true;

        function toggleDropdown() {
            const isVisible = dropdown.style.display === 'block';
            dropdown.style.display = isVisible ? 'none' : 'block';
            display.querySelector('.multiselect-arrow').textContent = isVisible ? '▼' : '▲';
        }

        function hideDropdown() {
            dropdown.style.display = 'none';
            display.querySelector('.multiselect-arrow').textContent = '▼';
        }

        display.addEventListener('click', toggleDropdown);
        display.addEventListener('keydown', (e) => {
            if (e.key === 'Enter' || e.key === ' ') {
                e.preventDefault();
                toggleDropdown();
            }
        });

        const checkboxes = getCheckboxes();
        checkboxes.forEach(cb => {
            cb.addEventListener('change', updateDisplay);
        });

        document.addEventListener('click', (e) => {
            if (!container.contains(e.target)) {
                hideDropdown();
            }
        });
    }

    // Always update display (for when checkboxes are programmatically changed)
    updateDisplay();
}

function getSelectedOutcomes() {
    return getOutcomeCheckboxes().filter(cb => cb.checked).map(cb => getOutcomeValue(cb));
}

function getBuildTypeCheckboxes() {
    return Array.from(document.querySelectorAll('input[name="buildtype"]'));
}

function showLoading() {
    document.getElementById("loadingOverlay").style.display = "flex";
}

function hideLoading() {
    document.getElementById("loadingOverlay").style.display = "none";
}

// Store current warnings for re-display
let currentWarnings = [];

function showToast(message, icon = "⚠️", duration = 8000) {
    const container = document.getElementById("toastContainer");
    if (!container) return;

    const toast = document.createElement("div");
    toast.className = "toast";
    toast.innerHTML = `
        <span class="toast-icon">${icon}</span>
        <span class="toast-content">${message}</span>
        <button class="toast-close" title="Dismiss">&times;</button>
    `;

    // Add close button handler
    toast.querySelector(".toast-close").addEventListener("click", () => {
        closeToast(toast);
    });

    container.appendChild(toast);

    // Auto-dismiss after duration
    if (duration > 0) {
        setTimeout(() => {
            closeToast(toast);
        }, duration);
    }
}

function closeToast(toast) {
    if (!toast || toast.classList.contains("closing")) return;
    toast.classList.add("closing");
    setTimeout(() => {
        toast.remove();
    }, 300); // Match animation duration
}

function showWarnings(warnings) {
    if (!warnings || !Array.isArray(warnings) || warnings.length === 0) {
        currentWarnings = [];
        updateWarningIndicator();
        return;
    }
    currentWarnings = warnings;
    updateWarningIndicator();
    warnings.forEach(warning => {
        showToast(warning, "⚠️");
    });
}

function updateWarningIndicator() {
    const indicator = document.getElementById("warningIndicator");
    if (!indicator) return;
    indicator.style.display = currentWarnings.length > 0 ? "inline" : "none";
}

function redisplayWarnings() {
    if (currentWarnings.length === 0) return;
    currentWarnings.forEach(warning => {
        showToast(warning, "⚠️");
    });
}

function showCustomAlert(message, icon = "⚠️") {
    const overlay = document.getElementById("alertOverlay");
    const dialog = document.getElementById("customAlertDialog");
    const alertIcon = document.getElementById("alertIcon");
    const alertMessage = document.getElementById("alertMessage");

    // Set the message and icon
    alertMessage.textContent = message;
    alertIcon.textContent = icon;

    // Show overlay and dialog
    overlay.style.display = "block";
    dialog.style.display = "block";

    // Trigger animation after a short delay
    setTimeout(() => {
        dialog.classList.add("show");
    }, 10);
}

function hideCustomAlert() {
    const overlay = document.getElementById("alertOverlay");
    const dialog = document.getElementById("customAlertDialog");

    dialog.classList.remove("show");
    dialog.classList.add("hide");

    setTimeout(() => {
        dialog.style.display = "none";
        overlay.style.display = "none";
        dialog.classList.remove("hide");
    }, 400);
}

function createRow(result) {
    const row = document.createElement("tr");

    // Helper: format relative time
    function timeAgo(timestamp) {
        const now = new Date();
        const then = new Date(timestamp + " UTC");
        const seconds = Math.floor((now - then) / 1000);

        const intervals = [
            { label: 'year', seconds: 31536000 },
            { label: 'month', seconds: 2592000 },
            { label: 'week', seconds: 604800 },
            { label: 'day', seconds: 86400 },
            { label: 'hour', seconds: 3600 },
            { label: 'minute', seconds: 60 },
            { label: 'second', seconds: 1 }
        ];

        for (const interval of intervals) {
            const count = Math.floor(seconds / interval.seconds);
            if (count >= 1) {
                return `${count} ${interval.label}${count > 1 ? 's' : ''} ago`;
            }
        }
        return 'just now';
    }

    // Distinguish canceled builds from failures and builds still in progress.
    const outcome = result.outcome || "";
    const normalizedOutcome = outcome.toLowerCase().replace(/_/g, '');

    let simpleOutcome;
    if (outcome === "Success" || outcome === "success") {
        simpleOutcome = "✅";
    } else if (outcome === "Pending" || outcome === "pending") {
        simpleOutcome = "⏳";
    } else if (normalizedOutcome === "cancelled") {
        simpleOutcome = '<span class="outcome-cancelled cancelled-icon" role="img" aria-label="Canceled" title="Canceled">🚫</span>';
    } else if (normalizedOutcome === "builderror" || normalizedOutcome === "postbuilderror" ||
               normalizedOutcome === "itserror" ||
               normalizedOutcome === "releaseerror" || outcome === "failure") {
        simpleOutcome = "❌";
    } else {
        simpleOutcome = outcome;
    }

    // Build time + relative time
    const buildTime = result["time"];
    const localBuildTime = new Date(buildTime + " UTC").toLocaleString();
    const completedBuildTime = timeAgo(buildTime);
    const buildTimeDisplay = `${localBuildTime}<br><em style="color: #777;">(${completedBuildTime})</em>`;

    // Source commit link
    const shortCommit = result.commitish ? result.commitish.substring(0, 7) : '';
    const sourceLink = result.source && shortCommit ? `<a href="${result.source}/tree/${result.commitish}" target="_blank" title="View source tree">${shortCommit}</a>` : '';

    // PLRs column: Build, Post-Build, ITS, and Release pipeline icons with status colors
    const buildPipelineUrl = result["pipeline URL"] || "";
    const postBuildPipelineUrl = result["post_build_pipeline_url"] || "";
    const ecPipelineUrl = result["ec_pipeline_url"] || "";
    const releasePipelineUrl = result["release_pipeline_url"] || result["release_pipeline"] || "";

    // Post-build only applies when the image configured a post-build step, i.e. there is a
    // post_build_pipeline on the record (or the build failed specifically at post-build).
    const postBuildConfigured = !!postBuildPipelineUrl || normalizedOutcome === "postbuilderror";

    let plrsContent = '';

    // Determine pipeline statuses based on outcome and pipeline URL presence
    // Sequence is always: Build -> Post-Build -> ITS -> Release
    // If a stage fails, subsequent stages are not triggered (no URL)

    let buildStatus, postBuildStatus, itsStatus, releaseStatus;

    if (normalizedOutcome === "cancelled") {
        // The build PipelineRun was canceled before downstream stages could run.
        buildStatus = 'cancelled';
        postBuildStatus = 'not-run';
        itsStatus = 'not-run';
        releaseStatus = 'not-run';
    } else if (outcome === "BuildError" || normalizedOutcome === "builderror") {
        // Build failed, Post-Build/ITS/Release not triggered
        buildStatus = 'failed';
        postBuildStatus = 'not-run';
        itsStatus = 'not-run';
        releaseStatus = 'not-run';
    } else if (outcome === "PostBuildError" || normalizedOutcome === "postbuilderror") {
        // Build succeeded, Post-Build failed, ITS and Release not triggered
        buildStatus = 'success';
        postBuildStatus = 'failed';
        itsStatus = 'not-run';
        releaseStatus = 'not-run';
    } else if (outcome === "ItsError" || normalizedOutcome === "itserror") {
        // Build succeeded, Post-Build (if configured) succeeded, ITS failed, Release not triggered
        buildStatus = 'success';
        postBuildStatus = 'success';
        itsStatus = 'failed';
        releaseStatus = 'not-run';
    } else if (outcome === "ReleaseError" || normalizedOutcome === "releaseerror") {
        // Release failed - build succeeded, Post-Build (if configured) succeeded, ITS may or may not have run
        buildStatus = 'success';
        postBuildStatus = 'success';
        // ITS status depends on whether we have URL info
        itsStatus = ecPipelineUrl ? 'success' : 'not-run';
        // Release failed (outcome tells us this)
        releaseStatus = 'failed';
    } else if (outcome === "Success" || outcome === "success") {
        // All stages that were triggered succeeded
        buildStatus = 'success';
        postBuildStatus = 'success';
        itsStatus = ecPipelineUrl ? 'success' : 'not-run';
        releaseStatus = releasePipelineUrl ? 'success' : 'not-run';
    } else if (outcome === "failure") {
        // Legacy failure state: determine what failed based on pipeline URL presence
        buildStatus = 'success'; // Build must have succeeded to have an NVR
        postBuildStatus = 'success';
        if (!ecPipelineUrl) {
            // ITS not triggered, so build failed
            buildStatus = 'failed';
            postBuildStatus = 'not-run';
            itsStatus = 'not-run';
            releaseStatus = 'not-run';
        } else if (!releasePipelineUrl) {
            // ITS was triggered but Release wasn't, so ITS failed
            itsStatus = 'failed';
            releaseStatus = 'not-run';
        } else {
            // Both ITS and Release were triggered, so Release failed
            itsStatus = 'success';
            releaseStatus = 'failed';
        }
    } else if (outcome === "Pending" || outcome === "pending") {
        // Pending state: show what we know so far
        buildStatus = buildPipelineUrl ? 'pending' : 'not-run';
        postBuildStatus = postBuildPipelineUrl ? 'pending' : 'not-run';
        itsStatus = ecPipelineUrl ? 'pending' : 'not-run';
        releaseStatus = releasePipelineUrl ? 'pending' : 'not-run';
    } else {
        // Unknown outcome, show based on URL presence
        buildStatus = buildPipelineUrl ? 'unknown' : 'not-run';
        postBuildStatus = postBuildPipelineUrl ? 'unknown' : 'not-run';
        itsStatus = ecPipelineUrl ? 'unknown' : 'not-run';
        releaseStatus = releasePipelineUrl ? 'unknown' : 'not-run';
    }

    // Build pipeline icon - show status based on outcome
    let buildIcon, buildTitle, buildClass;
    if (buildStatus === 'not-run') {
        buildIcon = '⚪';
        buildTitle = 'Build not run';
        buildClass = 'plr-not-run';
    } else if (buildStatus === 'failed') {
        buildIcon = '🔴';
        buildTitle = 'Build failed';
        buildClass = '';
    } else if (buildStatus === 'success') {
        buildIcon = '🟢';
        buildTitle = 'Build succeeded';
        buildClass = '';
    } else if (buildStatus === 'pending') {
        buildIcon = '⏳';
        buildTitle = 'Build pending';
        buildClass = '';
    } else if (buildStatus === 'cancelled') {
        buildIcon = '🚫';
        buildTitle = 'Build canceled';
        buildClass = 'outcome-cancelled cancelled-icon';
    } else {
        buildIcon = '❓';
        buildTitle = 'Build status unknown';
        buildClass = '';
    }

    if (buildPipelineUrl && buildStatus !== 'not-run') {
        plrsContent += `<a href="${buildPipelineUrl}" target="_blank" title="${buildTitle}" class="plr-icon ${buildClass}">${buildIcon}</a> `;
    } else {
        plrsContent += `<span class="plr-icon plr-no-link ${buildClass}" title="${buildTitle}">${buildIcon}</span> `;
    }

    // Post-Build pipeline icon - only shown when the image configured a post-build step
    // (no post_build_pipeline on the record means post-build was not configured, so omit it)
    if (postBuildConfigured) {
        let postBuildIcon, postBuildTitle, postBuildClass;
        if (postBuildStatus === 'not-run') {
            postBuildIcon = '⚪';
            postBuildTitle = 'Post-Build did not run (earlier stage failed)';
            postBuildClass = 'plr-not-run';
        } else if (postBuildStatus === 'failed') {
            postBuildIcon = '🔴';
            postBuildTitle = 'Post-Build failed';
            postBuildClass = '';
        } else if (postBuildStatus === 'success') {
            postBuildIcon = '🟢';
            postBuildTitle = 'Post-Build succeeded';
            postBuildClass = '';
        } else if (postBuildStatus === 'pending') {
            postBuildIcon = '⏳';
            postBuildTitle = 'Post-Build pending';
            postBuildClass = '';
        } else {
            postBuildIcon = '❓';
            postBuildTitle = 'Post-Build status unknown';
            postBuildClass = '';
        }

        if (postBuildPipelineUrl && postBuildStatus !== 'not-run') {
            plrsContent += `<a href="${postBuildPipelineUrl}" target="_blank" title="${postBuildTitle}" class="plr-icon ${postBuildClass}">${postBuildIcon}</a> `;
        } else {
            plrsContent += `<span class="plr-icon plr-no-link ${postBuildClass}" title="${postBuildTitle}">${postBuildIcon}</span> `;
        }
    }

    // ITS pipeline icon - show status based on outcome
    let itsIcon, itsTitle, itsClass;
    if (itsStatus === 'not-run') {
        itsIcon = '⚪';
        itsTitle = 'ITS not run';
        itsClass = 'plr-not-run';
    } else if (itsStatus === 'failed') {
        itsIcon = '🔴';
        itsTitle = 'ITS checks failed';
        itsClass = '';
    } else if (itsStatus === 'success') {
        itsIcon = '🟢';
        itsTitle = 'ITS checks passed';
        itsClass = '';
    } else if (itsStatus === 'pending') {
        itsIcon = '⏳';
        itsTitle = 'ITS pending';
        itsClass = '';
    } else {
        itsIcon = '❓';
        itsTitle = 'ITS status unknown';
        itsClass = '';
    }

    if (ecPipelineUrl && itsStatus !== 'not-run') {
        plrsContent += `<a href="${ecPipelineUrl}" target="_blank" title="${itsTitle}" class="plr-icon ${itsClass}">${itsIcon}</a> `;
    } else {
        plrsContent += `<span class="plr-icon plr-no-link ${itsClass}" title="${itsTitle}">${itsIcon}</span> `;
    }

    // Release pipeline icon - show status based on outcome (even if no URL)
    let releaseIcon, releaseTitle, releaseClass;
    if (releaseStatus === 'not-run') {
        releaseIcon = '⚪';
        releaseTitle = 'Release not run';
        releaseClass = 'plr-not-run';
    } else if (releaseStatus === 'failed') {
        releaseIcon = '🔴';
        releaseTitle = 'Release failed';
        releaseClass = '';
    } else if (releaseStatus === 'success') {
        releaseIcon = '🟢';
        releaseTitle = 'Release succeeded';
        releaseClass = '';
    } else if (releaseStatus === 'pending') {
        releaseIcon = '⏳';
        releaseTitle = 'Release pending';
        releaseClass = '';
    } else {
        releaseIcon = '❓';
        releaseTitle = 'Release status unknown';
        releaseClass = '';
    }

    if (releasePipelineUrl && releaseStatus !== 'not-run') {
        plrsContent += `<a href="${releasePipelineUrl}" target="_blank" title="${releaseTitle}" class="plr-icon ${releaseClass}">${releaseIcon}</a>`;
    } else {
        plrsContent += `<span class="plr-icon plr-no-link ${releaseClass}" title="${releaseTitle}">${releaseIcon}</span>`;
    }

    // Create the row
    const groupParam = result["group"] ? `&group=${encodeURIComponent(result["group"])}` : '';
    const outcomeParam = result.outcome ? `&outcome=${encodeURIComponent(result.outcome)}` : '';
    const typeParam = result.type ? `&type=${encodeURIComponent(result.type)}` : '';
    const buildType = result.type ? result.type.charAt(0).toUpperCase() + result.type.slice(1) : '';
    const isOpenShiftJob = /^https?:\/\/console-openshift-console\./i.test(result["art-job-url"] || "");
    const artJobIcon = isOpenShiftJob ? 'openshift-icon.svg' : 'jenkins-icon.png';
    const artJobPlatform = isOpenShiftJob ? 'OpenShift' : 'Jenkins';
    row.innerHTML = `
        <td data-column="name">${result["name"]}</td>
        <td data-column="outcome">${simpleOutcome}</td>
        <td data-column="type">${buildType}</td>
        <td data-column="nvr" class="nvr-td"><a href="/build?nvr=${result.nvr}&record_id=${result.record_id}${groupParam}${outcomeParam}${typeParam}" target="_blank" title="Build details">${result.nvr}</a></td>
        <td data-column="source">${sourceLink}</td>
        <td data-column="assembly">${result["assembly"]}</td>
        <td data-column="group">${result["group"]}</td>
        <td data-column="time">${buildTimeDisplay}</td>
        <td data-column="plrs">${plrsContent}</td>
        <td data-column="links">
            <a href="/logs?nvr=${result.nvr}&record_id=${result.record_id}${groupParam}" target="_blank" title="Build logs">📜️</a>
            <a href="${result["art-job-url"]}" target="_blank" title="ART job URL"><img src="/static/images/${artJobIcon}" alt="${artJobPlatform}" style="width: 20px; height: 20px; vertical-align: middle;"></a>
        </td>
    `;

    return row;
}

const MAX_RESULTS = 1000;

function updateStatusBar(cachedCount, displayedCount) {
    const statusMessage = document.getElementById("statusMessage");

    if (cachedCount === 0) {
        statusMessage.textContent = "No results loaded";
        return;
    }

    let message = `Showing ${displayedCount} results`;
    if (cachedCount >= MAX_RESULTS) {
        message += ` — May be truncated (limit: ${MAX_RESULTS})`;
    }
    statusMessage.textContent = message;
}

/**
 * Shows a real-time preview of how many results would match current filter criteria.
 */
function updateFilterPreview() {
    const filterPreview = document.getElementById("filterPreview");

    // Only show preview if we have cached results
    if (!cachedResults || cachedResults.length === 0) {
        filterPreview.style.display = "none";
        return;
    }
    if (outcomesNeedFetch()) {
        filterPreview.style.display = "none";
        return;
    }

    // Calculate how many results would match current filters
    const form = document.getElementById("searchForm");
    const formData = new FormData(form);

    // Deduplicate raw cached results first, then apply filters
    const deduplicated = filterDuplicatePending(cachedResults);
    const preFilteredResults = deduplicated.filter(result => matchesFilters(result, formData));
    const previewCount = preFilteredResults.length;
    const currentDisplayedCount = document.querySelectorAll("#resultsTable tbody tr:not(.virtual-padding-top):not(.virtual-padding-bottom)").length;

    // Only show preview if filter criteria would change the results
    if (previewCount !== currentDisplayedCount) {
        filterPreview.textContent = `⚡ Preview: ${previewCount} results with current filters`;
        filterPreview.style.display = "inline";
    } else {
        filterPreview.style.display = "none";
    }
}

/**
 * Debounced version of updateFilterPreview for real-time updates.
 */
function debouncedFilterPreview() {
    clearTimeout(filterPreviewTimer);
    filterPreviewTimer = setTimeout(() => {
        updateFilterPreview();
    }, 300); // 300ms debounce
}

function displayResults(results) {
    const tableBody = document.querySelector("#resultsTable tbody");
    tableBody.innerHTML = "";

    // Results are already deduplicated (either from performSearch or from cachedResults)
    let filteredResults = results;

    // Apply sorting if a column is selected
    if (currentSortColumn && currentSortDirection) {
        filteredResults = sortResults(filteredResults, currentSortColumn, currentSortDirection);
    }

    if (filteredResults.length === 0) {
        document.getElementById("noResultsMessage").style.display = "block";
    } else {
        document.getElementById("noResultsMessage").style.display = "none";
        filteredResults.forEach(result => {
            const row = createRow(result);
            tableBody.appendChild(row);
        });

        // Reapply column visibility to newly created rows
        const visibility = loadColumnVisibility();
        applyColumnVisibility(visibility);
    }

    // For status bar: use lastDisplayedResults if showing search results,
    // otherwise use deduplicated cached results (for frontend filters)
    const totalCount = lastDisplayedResults.length > 0 ? lastDisplayedResults.length : filterDuplicatePending(cachedResults).length;
    updateStatusBar(totalCount, filteredResults.length);

    // Hide filter preview when results are displayed
    const filterPreview = document.getElementById("filterPreview");
    if (filterPreview) {
        filterPreview.style.display = "none";
    }
}

function filterDuplicatePending(results) {
    // Group results by NVR
    const nvrGroups = {};

    results.forEach(result => {
        const nvr = result.nvr;
        if (!nvrGroups[nvr]) {
            nvrGroups[nvr] = [];
        }
        nvrGroups[nvr].push(result);
    });

    // Filter out pending builds that have a completed version
    const filteredResults = [];

    Object.values(nvrGroups).forEach(group => {
        // Check if there's both a pending and a completed build
        const hasPending = group.some(r => {
            const outcome = r.outcome;
            return outcome === 'Pending' || outcome === 'pending';
        });
        const isCompleted = result => outcomeMatchesSelection(result.outcome, ['Success', 'Failure', 'Cancelled']);
        const hasCompleted = group.some(isCompleted);

        if (hasPending && hasCompleted) {
            // Canceled builds are terminal too; hide their earlier pending records.
            filteredResults.push(...group.filter(isCompleted));
        } else {
            // Include all builds for this NVR
            filteredResults.push(...group);
        }
    });

    return filteredResults;
}

function performSearch(queryParams = null) {
    showLoading();
    const scrollContainer = document.querySelector(".results-container");
    scrollContainer.style.overflow = 'hidden';

    const form = document.getElementById("searchForm");
    const formData = queryParams || new FormData(form);
    const paramsKey = buildParamsKey(new URLSearchParams(formData));

    // Store user's selected outcomes for frontend filtering
    const selectedOutcomes = formData.getAll('outcome');

    const queryString = new URLSearchParams(formData).toString();
    const url = `/search?${queryString}`;

    fetch(url, {
        method: "GET",
        headers: { "X-Requested-With": "XMLHttpRequest" },
    })
    .then((response) => {
        if (!response.ok) {
            // Try to extract error message from response
            return response.text().then(text => {
                // Check if it's an HTML error page (Flask debug page)
                const titleMatch = text.match(/<title>([^<]+)/);
                if (titleMatch) {
                    throw new Error(titleMatch[1].replace(' // Werkzeug Debugger', '').trim());
                }
                throw new Error(`Server error: ${response.status} ${response.statusText}`);
            });
        }
        return response.json();
    })
    .then((data) => {
        // Check if the response contains an error
        if (data && data.error) {
            cachedResults = [];
            lastDisplayedResults = [];
            displayResults([]);
            hideLoading();
            scrollContainer.style.overflow = 'auto';
            showCustomAlert(data.error, "⚠️");
            return;
        }
        
        // Handle new response format with builds and warnings
        const builds = data.builds || data;  // Support both old and new format
        const warnings = data.warnings || [];

        // Cache the results scoped to the selected outcomes.
        cachedResults = builds;
        lastFetchedOutcomesKey = outcomesKey(selectedOutcomes);

        // Deduplicate and filter for display
        const deduplicated = filterDuplicatePending(builds);

        // Filter to selected outcomes if user specified any
        let resultsToDisplay = deduplicated;
        if (selectedOutcomes.length > 0) {
            resultsToDisplay = deduplicated.filter(result => {
                return outcomeMatchesSelection(result.outcome, selectedOutcomes);
            });
        }

        // Apply hermetic and other client-side filters (e.g., hermetic, engine)
        const form = document.getElementById("searchForm");
        const formData = new FormData(form);
        resultsToDisplay = resultsToDisplay.filter(result => matchesFilters(result, formData));

        // Track what we're displaying from this search
        lastDisplayedResults = resultsToDisplay;
        displayResults(resultsToDisplay);
        hideLoading();
        scrollContainer.style.overflow = 'auto';
        
        // Show any warnings as toast notifications
        showWarnings(warnings);
        
        lastSearchParamsKey = paramsKey;
        const filterButton = document.getElementById("filterButton");
        if (filterButton) {
            filterButton.dataset.visible = 'false';
        }
        updateFilterButtonVisibility();
    })
    .catch((error) => {
        console.error("Search error:", error);
        hideLoading();
        scrollContainer.style.overflow = 'auto';
        cachedResults = [];
        lastDisplayedResults = [];
        displayResults([]);
        showCustomAlert(`Search failed: ${error.message}`, "❌");
        const filterButton = document.getElementById("filterButton");
        if (filterButton) {
            filterButton.dataset.visible = 'false';
        }
        updateFilterButtonVisibility();
    });
}

function filterResults() {
    const form = document.getElementById("searchForm");
    const formData = new FormData(form);
    if (outcomesNeedFetch(formData.getAll('outcome'))) {
        document.getElementById("searchButton").click();
        return;
    }

    // Clear lastDisplayedResults so status bar shows counts relative to deduplicated cache
    lastDisplayedResults = [];

    // Deduplicate raw cached results first, then apply filters
    const deduplicated = filterDuplicatePending(cachedResults);
    const filteredResults = deduplicated.filter(result => matchesFilters(result, formData));
    displayResults(filteredResults);
    const filterButton = document.getElementById("filterButton");
    if (filterButton) {
        filterButton.dataset.visible = 'true';
        filterButton.style.display = "inline-block";
    }

    // Hide filter preview after applying filters
    const filterPreview = document.getElementById("filterPreview");
    if (filterPreview) {
        filterPreview.style.display = "none";
    }
}

function downloadResults() {
    const form = document.getElementById("searchForm");
    const formData = new FormData(form);

    const filteredResults = cachedResults.filter(result => matchesFilters(result, formData));
    if (filteredResults.length === 0) {
        showCustomAlert("No results to download. Please perform a search first.");
        return;
    }

    // Convert results to JSON string (pretty-printed for readability)
    const jsonStr = JSON.stringify(filteredResults, null, 2);

    // Create a Blob with the JSON content
    const blob = new Blob([jsonStr], { type: "application/json" });

    // Create a temporary link and trigger download
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = "results.json"; // <-- filename
    document.body.appendChild(a);
    a.click();

    // Clean up
    document.body.removeChild(a);
    URL.revokeObjectURL(url);
}

/**
 * Check if a result's outcome matches any of the selected outcome filters.
 * Handles mapping of UI selections (Success, Failure, Cancelled, Pending) to actual database values.
 */
function outcomeMatchesSelection(resultOutcome, selectedOutcomes) {
    if (!selectedOutcomes || selectedOutcomes.length === 0) {
        return true; // No filter selected, match everything
    }

    for (const selectedOutcome of selectedOutcomes) {
        if (selectedOutcome === 'Success') {
            // Match Success or snake_case 'success'
            if (resultOutcome === 'Success' || resultOutcome === 'success') {
                return true;
            }
        } else if (selectedOutcome === 'Failure') {
            // Match all failure types: BuildError, PostBuildError, ItsError, ReleaseError (PascalCase and snake_case), or legacy 'failure'
            if (resultOutcome === 'BuildError' || resultOutcome === 'PostBuildError' ||
                resultOutcome === 'ItsError' ||
                resultOutcome === 'ReleaseError' || resultOutcome === 'build_error' ||
                resultOutcome === 'post_build_error' ||
                resultOutcome === 'its_error' || resultOutcome === 'release_error' ||
                resultOutcome === 'failure') {
                return true;
            }
        } else if (selectedOutcome === 'Cancelled' || selectedOutcome === 'cancelled') {
            if (resultOutcome === 'Cancelled' || resultOutcome === 'cancelled') {
                return true;
            }
        } else if (selectedOutcome === 'Pending') {
            // Match Pending or snake_case 'pending'
            if (resultOutcome === 'Pending' || resultOutcome === 'pending') {
                return true;
            }
        }
    }

    return false; // No match found
}

function matchesFilters(result, filterParams) {
    // Collect all selected outcomes first (multi-select)
    const selectedOutcomes = filterParams.getAll('outcome');
    const selectedBuildTypes = filterParams.getAll('buildtype');

    // Check outcome filter (must match at least one selected outcome)
    if (selectedOutcomes.length > 0) {
        if (!outcomeMatchesSelection(result['outcome'], selectedOutcomes)) {
            return false;
        }
    }

    // Check build type filter (must match at least one selected type)
    if (selectedBuildTypes.length > 0) {
        if (!result['type'] || !selectedBuildTypes.includes(result['type'])) {
            return false;
        }
    }

    for (let [key, value] of filterParams.entries()) {
        // Skip outcome and buildtype - already handled above
        if (key === "outcome" || key === "buildtype") {
            continue;
        }

        if (!value) continue; // Skip empty filter values (but check outcome first since it's handled separately)

        if (key == 'group') {
            // Support wildcard '*' for group, and treat empty as match-all
            if (value === '*') {
                continue; // Match all groups
            }
            // Support wildcards in group (e.g., "openshift-*", "okd*")
            if (value.includes('*')) {
                // Convert shell-style wildcard to regex pattern
                // Escape special regex chars except *, then replace * with .*
                const regexPattern = value.replace(/[.+?^${}()|[\]\\]/g, '\\$&').replace(/\*/g, '.*');
                const regex = new RegExp('^' + regexPattern + '$');
                if (!result['group'] || !regex.test(result['group'])) {
                    return false;
                }
            } else {
                // Exact match for non-wildcard groups
                if (result['group'] != value) {
                    return false;
                }
            }
        } else if (key == 'record_id') {
            if (!result['record_id'] || result['record_id'] !== value) {
                return false;
            }
        } else if (key == 'commitish') {
            // Starts-with matching for commitish/source commit (case-insensitive)
            if (!result['commitish'] || !result['commitish'].toLowerCase().startsWith(value.toLowerCase())) {
                return false;
            }
        } else if (key == 'source_repo') {
            // Pattern match since displayed names have https://github.com/ stripped
            if (!result['source'] || !result['source'].toLowerCase().includes(value.toLowerCase())) {
                return false;
            }
        } else if (key == 'image_sha_tag') {
            // OR logic: matches image_pullspec with sha256:{value} OR image_tag containing value OR nvr containing value
            const lowerValue = value.toLowerCase();
            const pullspecMatch = result['image_pullspec'] && result['image_pullspec'].toLowerCase().includes('sha256:' + lowerValue);
            const tagMatch = result['image_tag'] && result['image_tag'].toLowerCase().includes(lowerValue);
            const nvrMatch = result['nvr'] && result['nvr'].toLowerCase().includes(lowerValue);
            if (!pullspecMatch && !tagMatch && !nvrMatch) {
                return false;
            }
        } else if (key == 'dateRange') {
            const resultDate = new Date(result['completed']);
            // Parse date range "YYYY-MM-DD to YYYY-MM-DD"
            const dates = value.split(' to ');
            if (dates.length >= 1 && dates[0]) {
                const startDate = new Date(dates[0]);
                if (resultDate < startDate) {
                    return false;
                }
            }
            if (dates.length >= 2 && dates[1]) {
                const endDate = new Date(dates[1]);
                // Set end date to end of day
                endDate.setHours(23, 59, 59, 999);
                if (resultDate > endDate) {
                return false;
                }
            }
        } else if (key == 'engine') {
            if (value != 'both' && result['engine'] != value) {
                return false;
            }
        } else if (key == 'hermetic') {
            if (value != 'both') {
                // Convert string 'true'/'false' to boolean for comparison
                const filterValue = value === 'true';
                if (result['hermetic'] !== filterValue) {
                    return false;
                }
            }
        } else if (key == 'assembly') {
            // '*' matches any assembly
            if (value != '*' && result['assembly'] != value) {
                return false;
            }
        } else {
            try {
                const regex = new RegExp(value, "i");
                if (!regex.test(result[key])) {
                    return false;
                }
            } catch (e) {
                console.error(`Invalid regex for '${key}': ${value}`, e);
                return false;
            }
        }
    }

    return true;
}

function setupStaticAutocomplete(input, dropdown, options) {
    let highlightedIdx = -1;

    function filterOptions(query) {
        // For small option lists, always show all options
        // This ensures users see all choices even when field has a value
        if (options.length <= 5) return options;
        if (!query) return options;
        const lowercaseQuery = query.toLowerCase();
        return options.filter(opt => opt.toLowerCase().includes(lowercaseQuery));
    }

    function showDropdown(items) {
        dropdown.innerHTML = '';
        highlightedIdx = -1;

        if (items.length === 0) {
            dropdown.style.display = 'none';
            return;
        }

        items.forEach((item, index) => {
            const div = document.createElement('div');
            div.className = 'autocomplete-item';
            div.textContent = item === '*' ? '* (any)' : item;
            div.dataset.value = item;
            div.dataset.index = index;

            div.addEventListener('click', () => {
                input.value = item;
                dropdown.style.display = 'none';
                highlightedIdx = -1;
                // Trigger change event to update filter button visibility
                input.dispatchEvent(new Event('change', { bubbles: true }));
            });

            dropdown.appendChild(div);
        });

        dropdown.style.display = 'block';
    }

    function hideDropdown() {
        dropdown.style.display = 'none';
        highlightedIdx = -1;
    }

    function highlightItem(index) {
        const items = dropdown.querySelectorAll('.autocomplete-item');
        items.forEach((item, i) => {
            item.classList.toggle('highlighted', i === index);
        });

        if (index >= 0 && items[index]) {
            items[index].scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        }
    }

    input.addEventListener('input', () => {
        const query = input.value.trim();
        const filtered = filterOptions(query);
        showDropdown(filtered);
    });

    input.addEventListener('focus', () => {
        const query = input.value.trim();
        const filtered = filterOptions(query);
        showDropdown(filtered);
    });

    input.addEventListener('keydown', (e) => {
        const items = dropdown.querySelectorAll('.autocomplete-item');
        const isVisible = dropdown.style.display === 'block';

        if (!isVisible) return;

        switch (e.key) {
            case 'ArrowDown':
                e.preventDefault();
                highlightedIdx = Math.min(highlightedIdx + 1, items.length - 1);
                highlightItem(highlightedIdx);
                break;
            case 'ArrowUp':
                e.preventDefault();
                highlightedIdx = Math.max(highlightedIdx - 1, -1);
                highlightItem(highlightedIdx);
                break;
            case 'Enter':
                e.preventDefault();
                if (highlightedIdx >= 0 && items[highlightedIdx]) {
                    input.value = items[highlightedIdx].dataset.value;
                    // Trigger change event to update filter button visibility
                    input.dispatchEvent(new Event('change', { bubbles: true }));
                }
                // If no item is highlighted, keep the user's custom value
                hideDropdown();
                break;
            case 'Escape':
                hideDropdown();
                break;
        }
    });

    document.addEventListener('click', (e) => {
        if (!input.contains(e.target) && !dropdown.contains(e.target)) {
            hideDropdown();
        }
    });
}

function setupSourceRepoAutocomplete(input, dropdown) {
    let highlightedIdx = -1;

    function filterRepos(query) {
        if (!query) return allSourceRepos;
        const lowercaseQuery = query.toLowerCase();
        return allSourceRepos.filter(repo => repo.toLowerCase().includes(lowercaseQuery));
    }

    function showDropdown(repos) {
        dropdown.innerHTML = '';
        highlightedIdx = -1;

        if (repos.length === 0) {
            dropdown.style.display = 'none';
            return;
        }

        repos.forEach((repo, index) => {
            const item = document.createElement('div');
            item.className = 'autocomplete-item';
            item.textContent = repo;
            item.dataset.index = index;

            item.addEventListener('click', () => {
                input.value = repo;
                dropdown.style.display = 'none';
                highlightedIdx = -1;
                // Trigger change event to update filter button visibility
                input.dispatchEvent(new Event('change', { bubbles: true }));
            });

            dropdown.appendChild(item);
        });

        dropdown.style.display = 'block';
    }

    function hideDropdown() {
        dropdown.style.display = 'none';
        highlightedIdx = -1;
    }

    function highlightItem(index) {
        const items = dropdown.querySelectorAll('.autocomplete-item');
        items.forEach((item, i) => {
            item.classList.toggle('highlighted', i === index);
        });

        if (index >= 0 && items[index]) {
            items[index].scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        }
    }

    input.addEventListener('input', () => {
        const query = input.value.trim();
        const filtered = filterRepos(query);
        showDropdown(filtered);
    });

    input.addEventListener('focus', () => {
        const query = input.value.trim();
        const filtered = filterRepos(query);
        showDropdown(filtered);
    });

    input.addEventListener('keydown', (e) => {
        const items = dropdown.querySelectorAll('.autocomplete-item');
        const isVisible = dropdown.style.display === 'block';

        if (!isVisible) return;

        switch (e.key) {
            case 'ArrowDown':
                e.preventDefault();
                highlightedIdx = Math.min(highlightedIdx + 1, items.length - 1);
                highlightItem(highlightedIdx);
                break;
            case 'ArrowUp':
                e.preventDefault();
                highlightedIdx = Math.max(highlightedIdx - 1, -1);
                highlightItem(highlightedIdx);
                break;
            case 'Enter':
                e.preventDefault();
                if (highlightedIdx >= 0 && items[highlightedIdx]) {
                    input.value = items[highlightedIdx].textContent;
                    // Trigger change event to update filter button visibility
                    input.dispatchEvent(new Event('change', { bubbles: true }));
                }
                // If no item is highlighted, keep the user's custom value
                hideDropdown();
                break;
            case 'Escape':
                hideDropdown();
                break;
        }
    });

    document.addEventListener('click', (e) => {
        if (!input.contains(e.target) && !dropdown.contains(e.target)) {
            hideDropdown();
        }
    });
}

function setupAutocomplete(input, dropdown) {
    function filterBranches(query) {
        if (!query) return allBranches;

        const lowercaseQuery = query.toLowerCase();
        return allBranches.filter(branch =>
            branch.toLowerCase().includes(lowercaseQuery)
        );
    }

    function showDropdown(branches) {
        dropdown.innerHTML = '';
        highlightedIndex = -1;

        if (branches.length === 0) {
            dropdown.style.display = 'none';
            return;
        }

        branches.forEach((branch, index) => {
            const item = document.createElement('div');
            item.className = 'autocomplete-item';
            item.textContent = branch;
            item.dataset.index = index;

            item.addEventListener('click', () => {
                input.value = branch;
                dropdown.style.display = 'none';
                highlightedIndex = -1;
                // Trigger change event to update filter button visibility
                input.dispatchEvent(new Event('change', { bubbles: true }));
            });

            dropdown.appendChild(item);
        });

        dropdown.style.display = 'block';
    }

    function hideDropdown() {
        dropdown.style.display = 'none';
        highlightedIndex = -1;
    }

    function highlightItem(index) {
        const items = dropdown.querySelectorAll('.autocomplete-item');
        items.forEach((item, i) => {
            item.classList.toggle('highlighted', i === index);
        });

        // Scroll highlighted item into view
        if (index >= 0 && items[index]) {
            items[index].scrollIntoView({
                behavior: 'smooth',
                block: 'nearest'
            });
        }
    }

    // Input event for filtering
    input.addEventListener('input', () => {
        const query = input.value.trim();
        const filteredBranches = filterBranches(query);
        showDropdown(filteredBranches);
    });

    // Focus event to show dropdown
    input.addEventListener('focus', () => {
        const query = input.value.trim();
        const filteredBranches = filterBranches(query);
        showDropdown(filteredBranches);
    });

    // Keyboard navigation
    input.addEventListener('keydown', (e) => {
        const items = dropdown.querySelectorAll('.autocomplete-item');
        const isVisible = dropdown.style.display === 'block';

        if (!isVisible) return;

        switch (e.key) {
            case 'ArrowDown':
                e.preventDefault();
                highlightedIndex = Math.min(highlightedIndex + 1, items.length - 1);
                highlightItem(highlightedIndex);
                break;
            case 'ArrowUp':
                e.preventDefault();
                highlightedIndex = Math.max(highlightedIndex - 1, -1);
                highlightItem(highlightedIndex);
                break;
            case 'Enter':
                e.preventDefault();
                if (highlightedIndex >= 0 && items[highlightedIndex]) {
                    // Select the highlighted item
                    input.value = items[highlightedIndex].textContent;
                    // Trigger change event to update filter button visibility
                    input.dispatchEvent(new Event('change', { bubbles: true }));
                }
                // If no item is highlighted, keep the user's custom value
                hideDropdown();
                break;
            case 'Escape':
                hideDropdown();
                break;
        }
    });

    // Click outside to hide dropdown
    document.addEventListener('click', (e) => {
        if (!input.contains(e.target) && !dropdown.contains(e.target)) {
            hideDropdown();
        }
    });
}

// Extract datetime from NVR string (format YYYYMMDDHHMM embedded in NVR)
function extractNvrDatetime(nvr) {
    if (!nvr) return null;
    const match = nvr.match(/-(\d{12})\./);
    if (!match) return null;
    try {
        const dtStr = match[1];
        const year = parseInt(dtStr.substring(0, 4));
        const month = parseInt(dtStr.substring(4, 6)) - 1; // JS months are 0-indexed
        const day = parseInt(dtStr.substring(6, 8));
        return new Date(year, month, day);
    } catch (e) {
        return null;
    }
}

// Column visibility management
const COLUMN_VISIBILITY_KEY = 'columnVisibility';

function loadColumnVisibility() {
    const saved = localStorage.getItem(COLUMN_VISIBILITY_KEY);
    if (saved) {
        try {
            return JSON.parse(saved);
        } catch (e) {
            console.error('Error parsing column visibility from localStorage:', e);
        }
    }
    // Default: all columns visible
    return {
        name: true,
        outcome: true,
        nvr: true,
        source: true,
        assembly: true,
        group: true,
        time: true,
        plr: true,
        its: true,
        links: true
    };
}

function saveColumnVisibility(visibility) {
    localStorage.setItem(COLUMN_VISIBILITY_KEY, JSON.stringify(visibility));
}

function applyColumnVisibility(visibility) {
    // Apply to table headers
    document.querySelectorAll('th[data-column]').forEach(th => {
        const column = th.dataset.column;
        if (visibility[column] === false) {
            th.classList.add('hidden');
        } else {
            th.classList.remove('hidden');
        }
    });

    // Apply to table cells
    document.querySelectorAll('td[data-column]').forEach(td => {
        const column = td.dataset.column;
        if (visibility[column] === false) {
            td.classList.add('hidden');
        } else {
            td.classList.remove('hidden');
        }
    });
}

function setupColumnVisibilityToggle() {
    const toggleIcon = document.getElementById('columnToggleIcon');
    const dropdown = document.getElementById('columnVisibilityDropdown');
    const checkboxes = dropdown.querySelectorAll('input[type="checkbox"]');

    // Load saved visibility state
    const visibility = loadColumnVisibility();

    // Set checkbox states from saved visibility
    checkboxes.forEach(cb => {
        const column = cb.dataset.column;
        cb.checked = visibility[column] !== false;
    });

    // Apply initial visibility
    applyColumnVisibility(visibility);

    // Toggle dropdown on icon click
    toggleIcon.addEventListener('click', (e) => {
        e.stopPropagation();
        const isVisible = dropdown.style.display === 'block';
        dropdown.style.display = isVisible ? 'none' : 'block';
    });

    // Handle checkbox changes
    checkboxes.forEach(cb => {
        cb.addEventListener('change', () => {
            const column = cb.dataset.column;
            visibility[column] = cb.checked;
            saveColumnVisibility(visibility);
            applyColumnVisibility(visibility);
        });
    });

    // Close dropdown when clicking outside
    document.addEventListener('click', (e) => {
        if (!toggleIcon.contains(e.target) && !dropdown.contains(e.target)) {
            dropdown.style.display = 'none';
        }
    });
}

document.addEventListener("DOMContentLoaded", () => {
    // Setup column visibility toggle
    setupColumnVisibilityToggle();

    // Setup column sorting
    loadSortState();
    setupColumnSorting();
    updateSortIndicators();

    // Check URL parameters to determine date range initialization
    const urlParams = new URLSearchParams(window.location.search);
    const urlDateRange = urlParams.get('dateRange');
    const urlNvr = urlParams.get('nvr');

    let datePickerDefault = null;
    
    if (urlDateRange) {
        // Use explicit dateRange from URL
        const dates = urlDateRange.split(' to ');
        if (dates.length >= 2) {
            datePickerDefault = [dates[0], dates[1]];
        } else if (dates.length === 1 && dates[0]) {
            datePickerDefault = [dates[0]];
        }
    } else if (urlNvr && extractNvrDatetime(urlNvr)) {
        // NVR has embedded datetime - leave dateRange empty so backend derives it
        datePickerDefault = null;
    } else {
        // Default: 2 days ago to today
        const startDate = new Date();
        startDate.setDate(startDate.getDate() - 2);
        const endDate = new Date();
        datePickerDefault = [startDate, endDate];
    }

    // Initialize flatpickr and store instance
    datePickerInstance = flatpickr("#dateRange", {
        mode: "range",
        dateFormat: "Y-m-d",
        defaultDate: datePickerDefault,
        onOpen: []
    });

    // Setup date preset buttons
    setupDatePresets();

    // Determine initial active preset based on default date range
    if (!urlDateRange && !urlNvr) {
        // Default is 2 days, mark "Custom" as active
        updateDatePresetButtons('custom');
    } else if (urlDateRange) {
        // User has explicit date range, mark as Custom
        updateDatePresetButtons('custom');
    }

    hideLoading();

    // Check if we're on a search results page (from server-side render)
    const isSearchPage = document.body.dataset.isSearchPage === 'true';

    const form = document.getElementById("searchForm");

    // CRITICAL: Setup checkboxes from URL params BEFORE performing any search
    // This ensures that URL parameters are properly applied to multi-select fields
    normalizeOutcomeCheckboxValues();

    // Setup Outcome multi-select
    setupMultiSelect('outcome-container', 'outcome-display', 'outcome-dropdown');
    setupMultiSelect('buildtype-container', 'buildtype-display', 'buildtype-dropdown', updateBuildTypeDisplay, getBuildTypeCheckboxes);

    document.getElementById('outcome-container').addEventListener('change', event => {
        if (event.target.id === 'outcome-all') {
            getOutcomeCheckboxes().forEach(checkbox => {
                checkbox.checked = event.target.checked;
            });
        }
        updateOutcomeDisplay();

        // Store individual outcomes so existing search URLs restore the selection.
        const params = new URLSearchParams(window.location.search);
        params.delete('outcome');
        getSelectedOutcomes().forEach(outcome => params.append('outcome', outcome));
        const query = params.toString();
        window.history.replaceState(
            window.history.state, '',
            `${window.location.pathname}${query ? '?' + query : ''}${window.location.hash}`
        );
    });

    // Set outcome checkboxes from URL if present
    if (urlParams.has('outcome')) {
        const outcomes = urlParams.getAll('outcome');
        const checkboxes = getOutcomeCheckboxes();
        checkboxes.forEach(cb => {
            const value = getOutcomeValue(cb);
            cb.checked = outcomes.includes(value) || (value === 'Cancelled' && outcomes.includes('cancelled'));
        });
        updateOutcomeDisplay();
    }

    // Set buildtype checkboxes from URL if present
    if (urlParams.has('buildtype')) {
        const buildtypes = urlParams.getAll('buildtype');
        const buildtypeCheckboxes = getBuildTypeCheckboxes();
        buildtypeCheckboxes.forEach(cb => {
            cb.checked = buildtypes.includes(cb.value);
        });
        updateBuildTypeDisplay();
    }

    // If we have initial results from server, cache raw results and deduplicate for display
    if (isSearchPage && window.initialResults) {
        // Cache the results scoped to the outcomes in the URL.
        cachedResults = window.initialResults;
        lastFetchedOutcomesKey = outcomesKey(urlParams.getAll('outcome'));

        // Deduplicate for display
        const deduplicated = filterDuplicatePending(window.initialResults);

        // Apply outcome filter from URL params if specified
        const selectedOutcomes = urlParams.getAll('outcome');
        let resultsToDisplay = deduplicated;
        if (selectedOutcomes.length > 0) {
            resultsToDisplay = deduplicated.filter(result => {
                return outcomeMatchesSelection(result.outcome, selectedOutcomes);
            });
        }

        // Apply hermetic and other client-side filters (e.g., hermetic, engine, group)
        // Use urlParams here since the form hasn't been populated from URL yet
        resultsToDisplay = resultsToDisplay.filter(result => matchesFilters(result, urlParams));

        // Track what we're displaying from this search
        lastDisplayedResults = resultsToDisplay;
        displayResults(resultsToDisplay);
        lastSearchParamsKey = buildParamsKey(urlParams);
        const filterButton = document.getElementById("filterButton");
        if (filterButton) {
            filterButton.dataset.visible = 'false';
        }
        updateFilterButtonVisibility();
    }
    // Otherwise, if we have search parameters, perform search
    else if (urlParams.size > 0) {
        // Populate form fields from URL (non-checkbox fields)
        urlParams.forEach((value, key) => {
            // Skip checkbox fields - they're already set above
            if (key === 'outcome' || key === 'buildtype') return;

            const input = form.querySelector(`[name="${key}"]`);
            if (input) input.value = value;
        });

        // Don't pass urlParams directly - let performSearch() read from the form
        // which now has all fields (including checkboxes) properly set
        performSearch();
        lastSearchParamsKey = buildParamsKey(getCurrentSearchParams());
    }
    else {
        lastSearchParamsKey = buildParamsKey(getCurrentSearchParams());
        const filterButton = document.getElementById("filterButton");
        if (filterButton) {
            filterButton.dataset.visible = 'false';
        }
        updateFilterButtonVisibility();
    }

    form.addEventListener('input', () => {
        updateFilterButtonVisibility();
        debouncedFilterPreview();
    });
    form.addEventListener('change', () => {
        updateFilterButtonVisibility();
        debouncedFilterPreview();
    });

    // Fetch all branches for autocomplete (independent of search)
    const groupInput = document.getElementById("group");
    const groupDropdown = document.getElementById("group-dropdown");

    fetch("/get_groups")
        .then((response) => response.json())
        .then((groups) => {
            allBranches = groups;

            // Set value from URL if present
            if (urlParams.has('group')) {
                groupInput.value = urlParams.get('group');
            }
        })
        .catch((error) => console.error("Error fetching groups:", error));

    // Setup autocomplete functionality
    setupAutocomplete(groupInput, groupDropdown);

    // Fetch source repos for autocomplete
    const sourceRepoInput = document.getElementById("source_repo");
    const sourceRepoDropdown = document.getElementById("source_repo-dropdown");

    fetch("/get_source_repos")
        .then((response) => response.json())
        .then((repos) => {
            allSourceRepos = repos;

            // Set value from URL if present
            if (urlParams.has('source_repo')) {
                sourceRepoInput.value = urlParams.get('source_repo');
            }
        })
        .catch((error) => console.error("Error fetching source repos:", error));

    // Setup source repo autocomplete
    setupSourceRepoAutocomplete(sourceRepoInput, sourceRepoDropdown);

    // Setup Assembly autocomplete with static options
    const assemblyInput = document.getElementById("assembly");
    const assemblyDropdown = document.getElementById("assembly-dropdown");
    const assemblyOptions = ["stream", "test", "*"];
    setupStaticAutocomplete(assemblyInput, assemblyDropdown, assemblyOptions);
});

document.getElementById("searchButton").addEventListener("click", function (event) {
    event.preventDefault();

    const form = document.getElementById("searchForm");
    const formData = new FormData(form);

    // Build clean query params - exclude empty values
    const queryParams = new URLSearchParams();
    for (const [key, value] of formData.entries()) {
        if (value && value.trim() !== '') {
            queryParams.append(key, value);
        }
    }

    // Update browser URL without reloading
    window.history.pushState({}, '', `/?${queryParams.toString()}`);

    performSearch(formData);
});

document.getElementById("filterButton").addEventListener("click", function (event) {
    event.preventDefault();
    filterResults();
});

document.getElementById("downloadButton").addEventListener("click", function (event) {
    event.preventDefault();
    downloadResults();
});

document.getElementById("warningIndicator").addEventListener("click", function() {
    redisplayWarnings();
});

document.getElementById("helpIcon").addEventListener("click", function() {
    const dialog = document.getElementById("instructionsDialog");
    dialog.style.display = "block";
    setTimeout(() => {
        dialog.classList.add("show");
    }, 10);
});

document.getElementById("closeDialogButton").addEventListener("click", function() {
    const dialog = document.getElementById("instructionsDialog");
    dialog.classList.remove("show");
    dialog.classList.add("hide");

    setTimeout(() => {
        dialog.style.display = "none";
        dialog.classList.remove("hide");
    }, 400);
});

document.getElementById("alertOkButton").addEventListener("click", function() {
    hideCustomAlert();
});

// Close alert when clicking on overlay
document.getElementById("alertOverlay").addEventListener("click", function() {
    hideCustomAlert();
});

document.querySelector(".sidebar-title a").addEventListener("click", function(e) {
    e.preventDefault();
    // Reset form
    const form = document.getElementById("searchForm");

    // Reset text inputs
    form.querySelector("#name").value = "";
    form.querySelector("#nvr").value = "";
    form.querySelector("#record_id").value = "";
    form.querySelector("#assembly").value = "stream";
    form.querySelector("#source_repo").value = "";
    form.querySelector("#commitish").value = "";
    form.querySelector("#art-job-url").value = "";

    // Reset outcome checkboxes (default: only success checked)
    const outcomeCheckboxes = getOutcomeCheckboxes();
    outcomeCheckboxes.forEach(cb => {
        cb.checked = getOutcomeValue(cb) === 'Success';
    });
    updateOutcomeDisplay();

    // Reset buildtype checkboxes (default: all checked)
    const buildtypeCheckboxes = getBuildTypeCheckboxes();
    buildtypeCheckboxes.forEach(cb => {
        cb.checked = true;
    });
    updateBuildTypeDisplay();

    // Reset select dropdowns
    form.querySelector("#engine").value = "konflux";
    form.querySelector("#hermetic").value = "both";
    form.querySelector("#group").value = "";

    // Reset date picker to default (2 days ago)
    const startDate = new Date();
    startDate.setDate(startDate.getDate() - 2);
    const endDate = new Date();
    if (datePickerInstance) {
        datePickerInstance.setDate([startDate, endDate]);
    }
    updateDatePresetButtons('custom');

    // Clear any existing search results
    cachedResults = [];
    lastDisplayedResults = [];
    document.querySelector("#resultsTable tbody").innerHTML = "";
    document.getElementById("noResultsMessage").style.display = "none";
    updateStatusBar(0, 0);

    // Clear the URL parameters
    window.history.pushState({}, document.title, window.location.pathname);

    // Clear cached results
    cachedResults = [];
    lastDisplayedResults = [];

    lastSearchParamsKey = buildParamsKey(getCurrentSearchParams());
    const filterButton = document.getElementById("filterButton");
    if (filterButton) {
        filterButton.dataset.visible = 'false';
    }
    updateFilterButtonVisibility();
});
