const homeSection = document.getElementById("homeSection");
const settingsSection = document.getElementById("settingsSection");
const gameSection = document.getElementById("gameSection");
const summarySection = document.getElementById("summarySection");
const statisticsSection = document.getElementById("statisticsSection");
const feedbackSection = document.getElementById("feedbackSection");
const feedbackForm = document.getElementById("feedbackForm");
const feedbackSubmitBtn = document.getElementById("feedbackSubmitBtn");
const feedbackStatus = document.getElementById("feedbackStatus");
const appMessage = document.getElementById("appMessage");
const startGameBtn = document.getElementById("startGameBtn");
const answerBtn = document.getElementById("answerBtn");
const hintBtn = document.getElementById("hintBtn");
const nextLevelBtn = document.getElementById("nextLevelBtn");
const continuePuzzleBtn = document.getElementById("continuePuzzleBtn");
const skipPuzzleBtn = document.getElementById("skipPuzzleBtn");
const skipLevelBtn = document.getElementById("skipLevelBtn");
const reportProblemBtn = document.getElementById("reportProblemBtn");
const reportForm = document.getElementById("reportForm");
const submitReportBtn = document.getElementById("submitReportBtn");
const restartBtn = document.getElementById("restartBtn");
const homeStartGameBtn = document.getElementById("homeStartGameBtn");
const continueGameBtn = document.getElementById("continueGameBtn");
const backHomeBtn = document.getElementById("backHomeBtn");
const notebookCanvas = document.getElementById("notebookCanvas");
const notebookContext = notebookCanvas.getContext("2d");
const sideNav = document.getElementById("sideNav");
const navBackdrop = document.getElementById("navBackdrop");

function initializeBackgroundMusic() {
    const tracks = window.PUZZLE_MUSIC_TRACKS || [];
    const audio = document.getElementById("backgroundMusic");
    const label = document.getElementById("musicTrackLabel");
    const enabledButton = document.getElementById("musicToggleBtn");
    const playButton = document.getElementById("musicPlayBtn");
    const previousButton = document.getElementById("musicPreviousBtn");
    const nextButton = document.getElementById("musicNextBtn");
    const volumeInput = document.getElementById("musicVolume");
    const promptButton = document.getElementById("musicAutoplayPrompt");
    const playlistToggle = document.getElementById("musicPlaylistToggle");
    const playlistPanel = document.getElementById("musicPlaylistPanel");
    const playlist = document.getElementById("musicPlaylist");
    const trackWindow = document.querySelector(".music-track-window");
    const controlsPanel = document.querySelector(".music-player-controls");
    if (!audio || !tracks.length) return;

    const key = "puzzle-game-music-v1";
    let saved = {};
    try { saved = JSON.parse(localStorage.getItem(key) || "{}"); } catch (_) {}
    let enabled = typeof saved.enabled === "boolean" ? saved.enabled : true;
    const savedPlaying = typeof saved.playing === "boolean" ? saved.playing : true;
    let shouldPlay = enabled && savedPlaying;
    let index = Number.isInteger(saved.index) && saved.index >= 0 && saved.index < tracks.length
        ? saved.index : Math.floor(Math.random() * tracks.length);
    let blocked = false;
    let titleAnimation = null;
    let reducedMotion = null;
    try {
        if (typeof window.matchMedia === "function") {
            reducedMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
        }
    } catch (_) {}

    function alignTrackToPanel() {
        const panelBounds = controlsPanel.getBoundingClientRect();
        trackWindow.style.setProperty("--music-panel-left", `${panelBounds.left}px`);
        trackWindow.style.top = `${panelBounds.bottom + 2}px`;
        createTitleAnimation();
        updateTitleAnimationState();
    }

    function createTitleAnimation() {
        if (titleAnimation) {
            try { titleAnimation.cancel(); } catch (_) {}
        }
        titleAnimation = null;
        label.classList.remove("is-css-animated");
        label.style.animation = "";
        label.style.animationPlayState = "";
        label.style.opacity = "";
        label.style.transform = "";
        if (reducedMotion && reducedMotion.matches) return;

        const panelBounds = controlsPanel.getBoundingClientRect();
        const labelLeft = label.getBoundingClientRect().left;
        const startX = panelBounds.right - labelLeft;
        const endX = panelBounds.left - labelLeft;
        label.style.setProperty("--music-title-start", `${startX}px`);
        label.style.setProperty("--music-title-end", `${endX}px`);
        const keyframes = [
            {transform: `translateX(${startX}px)`, opacity: 1},
            {transform: `translateX(${endX}px)`, opacity: 0}
        ];
        if (typeof label.animate === "function") {
            try {
                titleAnimation = label.animate(keyframes, {
                    duration: 19000, iterations: Infinity, easing: "linear"
                });
                titleAnimation.pause();
            } catch (_) {
                titleAnimation = null;
            }
        }
        if (!titleAnimation) {
            label.classList.add("is-css-animated");
            label.style.animationPlayState = "paused";
        }
    }

    function updateTitleAnimationState() {
        const playing = !audio.paused && enabled;
        if (titleAnimation) {
            if (playing) titleAnimation.play();
            else titleAnimation.pause();
        } else if (label.classList.contains("is-css-animated")) {
            label.style.animationPlayState = playing ? "running" : "paused";
        }
    }

    function persist() {
        try {
            localStorage.setItem(key, JSON.stringify({
                enabled, playing: enabled && shouldPlay, index,
                volume: audio.volume, time: audio.currentTime || 0
            }));
        } catch (_) {}
    }

    function updateTrack(restart) {
        const track = tracks[index];
        label.classList.remove("is-visible");
        void label.offsetWidth;
        label.textContent = `${track.title} — ${track.author}`;
        label.setAttribute("aria-label", `${track.title} — ${track.author}`);
        createTitleAnimation();
        if (audio.src !== new URL(track.src, window.location.href).href) {
            audio.src = track.src;
            audio.load();
        }
        if (restart) audio.currentTime = 0;
        persist();
        renderPlaylist();
    }

    function renderPlaylist() {
        playlist.replaceChildren();
        tracks.forEach(function (track, trackIndex) {
            const item = document.createElement("li");
            const button = document.createElement("button");
            const title = document.createElement("span");
            const author = document.createElement("small");
            button.type = "button";
            button.className = "music-playlist-item";
            title.className = "music-playlist-title";
            title.textContent = track.title;
            author.className = "music-playlist-author";
            author.textContent = track.author;
            button.append(title, author);
            if (trackIndex === index) {
                button.classList.add("is-current");
                button.setAttribute("aria-current", "true");
            }
            button.addEventListener("click", function () {
                index = trackIndex;
                enabled = true;
                updateTrack(true);
                playlistPanel.classList.add("hidden");
                playlistToggle.setAttribute("aria-expanded", "false");
                playlistToggle.setAttribute("aria-label", "開啟播放清單");
                playFromUserAction();
            });
            item.append(button);
            playlist.append(item);
        });
    }

    function updateControls() {
        enabledButton.textContent = enabled ? "♫" : "♪̸";
        enabledButton.setAttribute("aria-label", enabled ? "關閉音樂" : "開啟音樂");
        enabledButton.title = enabled ? "關閉音樂" : "開啟音樂";
        playButton.textContent = audio.paused ? "▶" : "Ⅱ";
        playButton.setAttribute("aria-label", audio.paused ? "播放音樂" : "暫停音樂");
        promptButton.classList.toggle("hidden", !blocked || !enabled);
        label.classList.add("is-visible");
        updateTitleAnimationState();
        renderPlaylist();
    }

    async function playFromUserAction() {
        blocked = false;
        if (!enabled) enabled = true;
        shouldPlay = true;
        persist();
        try { await audio.play(); } catch (_) { blocked = true; }
        persist();
        updateControls();
    }

    audio.volume = Number.isFinite(Number(saved.volume))
        ? Math.max(0, Math.min(1, Number(saved.volume))) : 0.35;
    alignTrackToPanel();
    window.addEventListener("resize", alignTrackToPanel);
    if (reducedMotion) {
        const handleMotionPreferenceChange = function () {
            createTitleAnimation();
            updateTitleAnimationState();
        };
        try {
            if (typeof reducedMotion.addEventListener === "function") {
                reducedMotion.addEventListener("change", handleMotionPreferenceChange);
            } else if (typeof reducedMotion.addListener === "function") {
                reducedMotion.addListener(handleMotionPreferenceChange);
            }
        } catch (_) {}
    }
    volumeInput.value = String(audio.volume);
    if (Number.isFinite(saved.time) && saved.time > 0) {
        audio.addEventListener("loadedmetadata", function restoreTime() {
            audio.currentTime = Math.min(saved.time, Math.max(0, audio.duration - 1));
        }, {once: true});
    }
    updateTrack(false);
    updateControls();

    enabledButton.addEventListener("click", function () {
        enabled = !enabled;
        if (enabled) playFromUserAction();
        else {
            shouldPlay = false;
            audio.pause();
            blocked = false;
            persist();
            updateControls();
        }
    });
    playButton.addEventListener("click", function () {
        if (audio.paused) playFromUserAction();
        else {
            shouldPlay = false;
            audio.pause();
            blocked = false;
            persist();
            updateControls();
        }
    });
    promptButton.addEventListener("click", playFromUserAction);
    playlistToggle.addEventListener("click", function () {
        const opening = playlistPanel.classList.contains("hidden");
        playlistPanel.classList.toggle("hidden", !opening);
        playlistToggle.setAttribute("aria-expanded", String(opening));
        playlistToggle.setAttribute("aria-label", opening ? "關閉播放清單" : "開啟播放清單");
    });
    previousButton.addEventListener("click", function () {
        index = (index + tracks.length - 1) % tracks.length;
        updateTrack(true);
        if (enabled && shouldPlay) playFromUserAction();
        else { audio.pause(); persist(); updateControls(); }
    });
    nextButton.addEventListener("click", function () {
        index = (index + 1) % tracks.length;
        updateTrack(true);
        if (enabled && shouldPlay) playFromUserAction();
        else { audio.pause(); persist(); updateControls(); }
    });
    volumeInput.addEventListener("input", function () {
        audio.volume = Number(volumeInput.value);
        persist();
    });
    audio.addEventListener("ended", function () {
        index = (index + 1) % tracks.length;
        updateTrack(true);
        if (enabled && shouldPlay) playFromUserAction();
    });
    audio.addEventListener("play", updateControls);
    audio.addEventListener("pause", function () {
        persist();
        updateControls();
    });
    audio.addEventListener("timeupdate", persist);
    if (enabled && shouldPlay) playFromUserAction();
}

initializeBackgroundMusic();

let currentGame = null;
let restoredGame = null;
let currentRoundKey = null;
let notebookStrokes = [];
let activeStroke = null;
let activeNotebookPointerId = null;
let notebookKey = null;
let selectedNotebookTool = "pen";
let selectedPenColor = "#252632";
let selectedBrushSize = 3;
let notebookUndoStack = [];
let notebookRedoStack = [];
let ruler = null;
let rulerInteraction = null;
let activeInteraction = null;
let selectedGameMode = "general";
let competitionTimerHandle = null;
let competitionSyncInFlight = false;
let feedbackReturnScrollY = 0;
let feedbackSubmissionId = null;
let currentNavigationScreen = "home";
let renderedSummaryGameId = null;

const HISTORY_STORAGE_KEY = "puzzle-game-history-v1";
const NAVIGATION_STATE_KEY = "puzzleGameNavigation";
const NAVIGATION_SCREENS = new Set([
    "home", "settings", "game", "summary", "statistics", "feedback"
]);

function modeLabel(mode) {
    return {
        general: "一般遊玩",
        infinite: "無限模式",
        competition: "競賽模式"
    }[mode] || "解謎冒險";
}

function formatScore(score) {
    return Number(score || 0).toFixed(1);
}

function showMessage(message) {
    appMessage.textContent = message || "";
    appMessage.classList.toggle("hidden", !message);
}

function closeSideNav() {
    sideNav.classList.remove("open");
    navBackdrop.classList.add("hidden");
    document.getElementById("menuToggleBtn").setAttribute("aria-expanded", "false");
}

function toggleSideNav() {
    const opening = !sideNav.classList.contains("open");
    sideNav.classList.toggle("open", opening);
    navBackdrop.classList.toggle("hidden", !opening);
    document.getElementById("menuToggleBtn").setAttribute(
        "aria-expanded",
        String(opening)
    );
}

function hideContentSections() {
    [
        homeSection,
        settingsSection,
        gameSection,
        summarySection,
        statisticsSection,
        feedbackSection
    ].forEach(function (section) {
        section.classList.add("hidden");
    });
}

function readNavigationEntry(state) {
    const source = state === undefined ? window.history.state : state;
    const entry = source && source[NAVIGATION_STATE_KEY];
    return entry && NAVIGATION_SCREENS.has(entry.screen) ? entry : null;
}

function screenFromLocationHash() {
    const screen = window.location.hash.slice(1);
    return NAVIGATION_SCREENS.has(screen) ? screen : null;
}

function writeNavigationEntry(screen, options) {
    const settings = options || {};
    const previous = readNavigationEntry();
    const replace = Boolean(settings.replace) || Boolean(
        previous && previous.screen === screen
    );

    if (!replace && previous) {
        const updatedPrevious = {...previous, scrollY: window.scrollY};
        window.history.replaceState(
            {...window.history.state, [NAVIGATION_STATE_KEY]: updatedPrevious},
            "",
            window.location.href
        );
    }

    const baseDepth = previous ? Number(previous.depth) || 0 : 0;
    const entry = {
        screen,
        mode: settings.mode || selectedGameMode,
        depth: replace ? baseDepth : baseDepth + 1,
        scrollY: 0,
        returnScreen: settings.returnScreen || previous?.screen || "home",
        returnScrollY: settings.returnScrollY === undefined
            ? Number(previous?.scrollY) || 0
            : settings.returnScrollY
    };
    const state = {
        ...(window.history.state || {}),
        [NAVIGATION_STATE_KEY]: entry
    };
    const method = replace ? "replaceState" : "pushState";
    window.history[method](
        state,
        "",
        `${window.location.pathname}${window.location.search}#${screen}`
    );
    currentNavigationScreen = screen;
    return entry;
}

function showNavigationScreen(screen, options) {
    const settings = options || {};
    const target = NAVIGATION_SCREENS.has(screen) ? screen : "home";
    currentNavigationScreen = target;
    closeSideNav();
    hideContentSections();

    if (target === "home") {
        homeSection.classList.remove("hidden");
    } else if (target === "settings") {
        settingsSection.classList.remove("hidden");
        updateSettingsForMode(settings.mode || selectedGameMode);
    } else if (target === "game") {
        if (currentGame && currentGame.phase === "finished") {
            writeNavigationEntry("summary", {replace: true, mode: currentGame.mode});
            showNavigationScreen("summary");
            return;
        }
        if (currentGame) {
            const gameKey = `${currentGame.game_id}|${currentGame.level}|`
                + `${currentGame.puzzle.title}|${currentGame.puzzle.question || ""}`;
            if (currentRoundKey !== gameKey) {
                renderGame(currentGame);
            } else {
                gameSection.classList.remove("hidden");
            }
        }
    } else if (target === "summary") {
        if (currentGame && currentGame.phase === "finished") {
            if (renderedSummaryGameId !== currentGame.game_id) {
                renderSummary(currentGame.summary);
            } else {
                summarySection.classList.remove("hidden");
            }
        }
    } else if (target === "statistics") {
        statisticsSection.classList.remove("hidden");
        if (settings.refresh) {
            renderStatistics();
            loadLeaderboard();
        }
    } else if (target === "feedback") {
        feedbackSection.classList.remove("hidden");
        const entry = readNavigationEntry();
        if (entry) feedbackReturnScrollY = Number(entry.returnScrollY) || 0;
        if (!feedbackSubmissionId) feedbackSubmissionId = createFeedbackSubmissionId();
    }

    showMessage("");
}

function navigateToScreen(screen, options) {
    const entry = writeNavigationEntry(screen, options);
    showNavigationScreen(screen, {
        ...(options || {}),
        returnScreen: entry.returnScreen
    });
}

function handleNavigationPopState(event) {
    let entry = readNavigationEntry(event.state);
    if (!entry) {
        const screen = screenFromLocationHash() || "home";
        entry = writeNavigationEntry(screen, {replace: true});
    }
    selectedGameMode = entry.mode || selectedGameMode;
    showNavigationScreen(entry.screen, {mode: entry.mode});
    window.requestAnimationFrame(function () {
        window.scrollTo({top: Number(entry.scrollY) || 0, behavior: "auto"});
    });
}

function initializeNavigation() {
    const existing = readNavigationEntry();
    const screen = existing?.screen || screenFromLocationHash() || "home";
    const mode = existing?.mode || selectedGameMode;
    if (!existing) {
        writeNavigationEntry(screen, {replace: true, mode});
    } else {
        currentNavigationScreen = screen;
        selectedGameMode = mode;
    }
    window.addEventListener("popstate", handleNavigationPopState);

    if (screen === "game" || screen === "summary") {
        hideContentSections();
        showMessage("正在恢復遊戲畫面…");
    } else {
        showNavigationScreen(screen, {mode});
        if (screen === "statistics") {
            renderStatistics();
            loadLeaderboard();
        }
    }
}

function updateSettingsForMode(mode) {
    selectedGameMode = mode;
    const details = {
        general: {
            icon: "🧩",
            title: "設定一般遊玩",
            description: "自訂題數與題型；本場總滿分固定為 500 分。",
            note: "每題基本分為 500 ÷ 題數，提示依比例調整該題得分。",
            button: "開始一般遊玩"
        },
        infinite: {
            icon: "♾️",
            title: "設定無限模式",
            description: "題型固定為混合推理，每答對一題獲得 25 分，達 500 分結束。",
            note: "選擇初始難度；後續難度將依作答提示數與跳過情形逐級調整。",
            button: "開始無限挑戰"
        },
        competition: {
            icon: "⏱️",
            title: "設定競賽模式",
            description: "固定中等難度、混合推理與 10 分鐘限時，每題答對 25 分。",
            note: "競賽期間不開放提示；計時依伺服器時間，不會因生成題目或重新整理暫停。",
            button: "開始 10 分鐘競賽"
        }
    }[mode];

    document.getElementById("settingsModeIcon").textContent = details.icon;
    document.getElementById("settingsModeTitle").textContent = details.title;
    document.getElementById("settingsModeDescription").textContent = details.description;
    document.getElementById("startNoteText").textContent = details.note;
    startGameBtn.textContent = details.button;

    document.getElementById("puzzleTypeGroup").classList.toggle("hidden", mode !== "general");
    document.getElementById("difficultyGroup").classList.toggle(
        "hidden",
        mode === "competition"
    );
    document.getElementById("generationModeGroup").classList.toggle(
        "hidden",
        mode !== "general"
    );
    document.getElementById("roundCountGroup").classList.toggle(
        "hidden",
        mode !== "general"
    );
    updateGeneralScorePreview();
}

function updateGeneralScorePreview() {
    const input = document.getElementById("roundCount");
    const preview = document.getElementById("generalScorePreview");
    const count = Number(input.value);
    if (!Number.isInteger(count) || count < 1 || count > 50) {
        preview.textContent = "題數請設定為 1 至 50 題；本次總滿分固定為 500 分。";
        return;
    }
    preview.textContent =
        `本次 ${count} 題，總滿分固定為 500 分；每題基礎分為 500 ÷ ${count}。`;
}

function openSettingsForMode(mode) {
    navigateToScreen("settings", {mode});
}

function openStatistics() {
    navigateToScreen("statistics", {refresh: true});
}

function showHome() {
    navigateToScreen("home");
}

function createFeedbackSubmissionId() {
    const bytes = new Uint8Array(16);
    if (window.crypto && typeof window.crypto.getRandomValues === "function") {
        window.crypto.getRandomValues(bytes);
    } else {
        bytes.forEach(function (_value, index) {
            bytes[index] = Math.floor(Math.random() * 256);
        });
    }
    return Array.from(bytes, function (byte) {
        return byte.toString(16).padStart(2, "0");
    }).join("");
}

function openFeedback() {
    closeSideNav();
    if (!feedbackSection.classList.contains("hidden")) return;

    feedbackReturnScrollY = window.scrollY;

    hideContentSections();
    showMessage("");
    Array.from(feedbackForm.elements).forEach(function (control) {
        control.disabled = false;
    });
    feedbackForm.reset();
    feedbackStatus.textContent = "";
    feedbackStatus.classList.remove("error");
    feedbackSubmissionId = createFeedbackSubmissionId();
    navigateToScreen("feedback", {
        returnScreen: currentNavigationScreen,
        returnScrollY: feedbackReturnScrollY
    });
    window.scrollTo({top: 0, behavior: "auto"});
}

function closeFeedback() {
    if (feedbackSection.classList.contains("hidden")) return;
    const entry = readNavigationEntry();
    if (entry && entry.screen === "feedback" && entry.depth > 0) {
        window.history.back();
        return;
    }
    const returnScreen = entry?.returnScreen || "home";
    writeNavigationEntry(returnScreen, {replace: true});
    showNavigationScreen(returnScreen);
    window.scrollTo({top: feedbackReturnScrollY, behavior: "auto"});
}

async function submitFeedback(event) {
    event.preventDefault();
    if (!feedbackForm.reportValidity()) return;

    const formData = new FormData(feedbackForm);
    const submitButton = feedbackSubmitBtn;
    const feedback = {
        category: formData.get("feedbackCategory"),
        title: String(formData.get("title") || "").trim(),
        details: String(formData.get("details") || "").trim(),
        submission_id: feedbackSubmissionId
    };
    submitButton.disabled = true;
    feedbackStatus.classList.remove("error");
    feedbackStatus.textContent = "正在送出回饋……";

    try {
        const result = await postJson("/api/feedback", feedback);
        feedbackStatus.textContent = result.message;
        Array.from(feedbackForm.elements).forEach(function (control) {
            control.disabled = true;
        });
    } catch (error) {
        feedbackStatus.classList.add("error");
        feedbackStatus.textContent = error.message;
        submitButton.disabled = false;
    }
}

async function requestJson(url, options) {
    const response = await fetch(url, options);
    let data;
    try {
        data = await response.json();
    } catch (error) {
        throw new Error("伺服器回應格式錯誤，請稍後重試。");
    }

    if (data.puzzle_disabled) {
        const roundContent = document.getElementById("roundContent");
        if (roundContent) roundContent.classList.add("hidden");
        if (data.success) {
            const reportThanks = document.getElementById("reportThanks");
            if (reportThanks) reportThanks.classList.remove("hidden");
            if (submitReportBtn) submitReportBtn.disabled = true;
        }
        if (response.status === 409 && url !== "/game_state") {
            try {
                const recovery = await requestJson("/game_state");
                if (recovery.game) {
                    applyGame(recovery.game);
                    showMessage("題目已停用，已在同一關替換。請繼續作答。");
                    return {
                        success: true,
                        puzzle_replaced: true,
                        operation_cancelled: true,
                        game: recovery.game
                    };
                }
            } catch (recoveryError) {
                // The stale question remains hidden while replacement is unavailable.
            }
        }
    }
    if (!response.ok || !data.success || data.puzzle_disabled) {
        throw new Error(data.message || "操作失敗，請稍後重試。");
    }
    if (data.puzzle_replaced && data.game) {
        applyGame(data.game);
        showMessage("題目已停用，已在同一關替換。請繼續作答。");
    }
    return data;
}

function postJson(url, body) {
    return requestJson(url, {
        method: "POST",
        headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body || {})
    });
}

function setCipherReference(mapping) {
    const reference = document.getElementById("cipherReference");
    const grid = document.getElementById("cipherGrid");
    const rule = document.getElementById("cipherRule");
    grid.replaceChildren();

    if (!mapping || !Array.isArray(mapping.pairs) || mapping.pairs.length !== 26) {
        reference.classList.add("hidden");
        return;
    }

    rule.textContent = mapping.applies_to_puzzle
        ? `本題明確採用 ${mapping.rule} 編碼規則。`
        : "英文字母序號參考：A=1，B=2…Z=26。";
    mapping.pairs.forEach(function (pair) {
        const cell = document.createElement("span");
        cell.className = "cipher-pair";
        cell.setAttribute("role", "listitem");
        cell.textContent = `${pair.letter} = ${pair.number}`;
        grid.appendChild(cell);
    });
    reference.classList.remove("hidden");
}

function getNotebookStorageKey(game) {
    return `puzzle-notes:${game.game_id}:${game.level}`;
}

function validNotebookColor(color) {
    return typeof color === "string" && /^#[0-9a-f]{6}$/i.test(color);
}

function normalizeNotebookObject(item) {
    if (!item || typeof item !== "object") return null;
    const color = validNotebookColor(item.color) ? item.color : "#252632";
    const defaultWidth = item.tool === "eraser" ? 0.04 : 0.005;
    const lineWidth = Number.isFinite(item.lineWidth) && item.lineWidth > 0
        ? item.lineWidth
        : defaultWidth;

    if (item.type === "table") {
        if (![item.x, item.y, item.width, item.height].every(Number.isFinite)) {
            return null;
        }
        return {
            type: "table",
            x: item.x,
            y: item.y,
            width: item.width,
            height: item.height,
            rows: Number.isInteger(item.rows) ? Math.max(1, Math.min(12, item.rows)) : 4,
            columns: Number.isInteger(item.columns)
                ? Math.max(1, Math.min(12, item.columns))
                : 4,
            color,
            lineWidth
        };
    }

    const type = item.type === "line" ? "line" : "stroke";
    if (
        !Array.isArray(item.points) ||
        !item.points.length ||
        !item.points.every(function (point) {
            return point && Number.isFinite(point.x) && Number.isFinite(point.y);
        })
    ) {
        return null;
    }
    return {
        type,
        tool: item.tool === "eraser" ? "eraser" : "pen",
        color,
        lineWidth,
        points: item.points.map(function (point) {
            return {
                x: Math.max(0, Math.min(1, point.x)),
                y: Math.max(0, Math.min(1, point.y))
            };
        })
    };
}

function setNotebookContextStyle(object) {
    notebookContext.globalCompositeOperation =
        object.tool === "eraser" ? "destination-out" : "source-over";
    notebookContext.strokeStyle = object.color || selectedPenColor;
    notebookContext.fillStyle = object.color || selectedPenColor;
    notebookContext.lineCap = "round";
    notebookContext.lineJoin = "round";
    notebookContext.lineWidth = Math.max(
        1,
        (object.lineWidth || 0.005) * notebookCanvas.clientWidth
    );
}

function drawNotebookStroke(stroke) {
    const width = notebookCanvas.clientWidth;
    const height = notebookCanvas.clientHeight;
    notebookContext.save();
    setNotebookContextStyle(stroke);

    if (stroke.type === "table") {
        const x = stroke.x * width;
        const y = stroke.y * height;
        const tableWidth = stroke.width * width;
        const tableHeight = stroke.height * height;
        notebookContext.beginPath();
        notebookContext.rect(x, y, tableWidth, tableHeight);
        for (let column = 1; column < stroke.columns; column += 1) {
            const xPosition = x + tableWidth * column / stroke.columns;
            notebookContext.moveTo(xPosition, y);
            notebookContext.lineTo(xPosition, y + tableHeight);
        }
        for (let row = 1; row < stroke.rows; row += 1) {
            const yPosition = y + tableHeight * row / stroke.rows;
            notebookContext.moveTo(x, yPosition);
            notebookContext.lineTo(x + tableWidth, yPosition);
        }
        notebookContext.stroke();
        notebookContext.restore();
        return;
    }

    if (!stroke.points || !stroke.points.length) {
        notebookContext.restore();
        return;
    }
    const points = stroke.points.map(function (point) {
        return {x: point.x * width, y: point.y * height};
    });
    if (points.length === 1) {
        notebookContext.beginPath();
        notebookContext.arc(
            points[0].x,
            points[0].y,
            notebookContext.lineWidth / 2,
            0,
            Math.PI * 2
        );
        notebookContext.fill();
    } else {
        notebookContext.beginPath();
        notebookContext.moveTo(points[0].x, points[0].y);
        points.slice(1).forEach(function (point) {
            notebookContext.lineTo(point.x, point.y);
        });
        notebookContext.stroke();
    }
    notebookContext.restore();
}

function resizeNotebookCanvas() {
    const rect = notebookCanvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;

    const pixelRatio = window.devicePixelRatio || 1;
    const pixelWidth = Math.round(rect.width * pixelRatio);
    const pixelHeight = Math.round(rect.height * pixelRatio);
    if (notebookCanvas.width !== pixelWidth || notebookCanvas.height !== pixelHeight) {
        notebookCanvas.width = pixelWidth;
        notebookCanvas.height = pixelHeight;
        notebookContext.setTransform(pixelRatio, 0, 0, pixelRatio, 0, 0);
        redrawNotebook();
    }
}

function redrawNotebook() {
    const rect = notebookCanvas.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    notebookContext.clearRect(0, 0, rect.width, rect.height);
    notebookStrokes.forEach(drawNotebookStroke);
    if (activeStroke) drawNotebookStroke(activeStroke);
    if (ruler) drawRuler();
}

function saveNotebook() {
    if (!notebookKey) return;
    try {
        localStorage.setItem(notebookKey, JSON.stringify(notebookStrokes));
    } catch (error) {
        showMessage("筆記仍可使用，但無法儲存到此裝置的瀏覽器。");
    }
}

function updateNotebookHistoryButtons() {
    document.getElementById("undoNotesBtn").disabled = notebookUndoStack.length === 0;
    document.getElementById("redoNotesBtn").disabled = notebookRedoStack.length === 0;
}

function recordNotebookObject(object) {
    notebookStrokes.push(object);
    notebookUndoStack.push({type: "add", object});
    notebookRedoStack = [];
    saveNotebook();
    updateNotebookHistoryButtons();
}

function clearCurrentNotebook() {
    if (!notebookStrokes.length) return;
    if (!window.confirm("確定要清空目前這一關的筆記嗎？")) return;
    notebookUndoStack.push({
        type: "clear",
        previous: notebookStrokes.slice()
    });
    notebookStrokes = [];
    notebookRedoStack = [];
    redrawNotebook();
    saveNotebook();
    updateNotebookHistoryButtons();
}

function undoNotebook() {
    const action = notebookUndoStack.pop();
    if (!action) return;
    if (action.type === "clear") {
        notebookStrokes = action.previous.slice();
    } else {
        const index = notebookStrokes.lastIndexOf(action.object);
        if (index >= 0) notebookStrokes.splice(index, 1);
    }
    notebookRedoStack.push(action);
    redrawNotebook();
    saveNotebook();
    updateNotebookHistoryButtons();
}

function redoNotebook() {
    const action = notebookRedoStack.pop();
    if (!action) return;
    if (action.type === "clear") {
        notebookStrokes = [];
    } else {
        notebookStrokes.push(action.object);
    }
    notebookUndoStack.push(action);
    redrawNotebook();
    saveNotebook();
    updateNotebookHistoryButtons();
}

function setNotebookColor(color) {
    if (!validNotebookColor(color)) return;
    selectedPenColor = color;
    document.querySelectorAll(".color-swatch").forEach(function (button) {
        button.classList.toggle("selected", button.dataset.color === color);
    });
    document.getElementById("customPenColor").value = color;
}

function updateBrushSize() {
    selectedBrushSize = Number(document.getElementById("brushSize").value);
    document.getElementById("brushSizeValue").textContent =
        `${selectedBrushSize} px`;
}

function loadNotebook(game) {
    notebookKey = getNotebookStorageKey(game);
    try {
        const saved = JSON.parse(localStorage.getItem(notebookKey) || "[]");
        notebookStrokes = Array.isArray(saved)
            ? saved.map(normalizeNotebookObject).filter(Boolean)
            : [];
    } catch (error) {
        notebookStrokes = [];
    }
    notebookUndoStack = notebookStrokes.map(function (object) {
        return {type: "add", object};
    });
    notebookRedoStack = [];
    activeStroke = null;
    activeNotebookPointerId = null;
    activeInteraction = null;
    rulerInteraction = null;
    ruler = null;
    document.getElementById("closeRulerBtn").classList.add("hidden");
    if (selectedNotebookTool === "ruler") setNotebookTool("pen");
    resizeNotebookCanvas();
    redrawNotebook();
    updateNotebookHistoryButtons();
}

function clearNotesForGame(gameId) {
    try {
        const keyPrefix = `puzzle-notes:${gameId}:`;
        for (let index = localStorage.length - 1; index >= 0; index -= 1) {
            const key = localStorage.key(index);
            if (key && key.startsWith(keyPrefix)) {
                localStorage.removeItem(key);
            }
        }
    } catch (error) {
        showMessage("遊戲已重新開始，但瀏覽器無法清除本機筆記。");
    }
    notebookStrokes = [];
    notebookUndoStack = [];
    notebookRedoStack = [];
    notebookKey = null;
    activeStroke = null;
    activeNotebookPointerId = null;
    activeInteraction = null;
    rulerInteraction = null;
    ruler = null;
    document.getElementById("closeRulerBtn").classList.add("hidden");
    setNotebookTool("pen");
    redrawNotebook();
    updateNotebookHistoryButtons();
}

function setNotebookTool(tool) {
    selectedNotebookTool = tool;
    document.querySelectorAll(".notebook-tools [data-tool]").forEach(function (button) {
        const selected = button.dataset.tool === tool;
        button.classList.toggle("active", selected);
        button.setAttribute("aria-pressed", String(selected));
    });
    document.getElementById("tableSettings").classList.toggle("hidden", tool !== "table");
    document.getElementById("closeRulerBtn").classList.toggle("hidden", !ruler);
    if (tool === "ruler" && !ruler) {
        ruler = {x: 0.5, y: 0.5, length: 0.72, angle: 0};
        document.getElementById("closeRulerBtn").classList.remove("hidden");
        redrawNotebook();
    }
}

function getRulerMetrics() {
    const width = notebookCanvas.clientWidth;
    return {
        width,
        length: ruler.length * width,
        height: 42
    };
}

function getRulerLocalPoint(point) {
    const width = notebookCanvas.clientWidth;
    const height = notebookCanvas.clientHeight;
    const x = point.x * width - ruler.x * width;
    const y = point.y * height - ruler.y * height;
    const cosine = Math.cos(ruler.angle);
    const sine = Math.sin(ruler.angle);
    return {
        x: x * cosine + y * sine,
        y: -x * sine + y * cosine
    };
}

function getRulerEdge(point) {
    if (!ruler) return null;
    const metrics = getRulerMetrics();
    const local = getRulerLocalPoint(point);
    if (Math.abs(local.x) > metrics.length / 2 + 8) return null;
    const topDistance = Math.abs(local.y + metrics.height / 2);
    const bottomDistance = Math.abs(local.y - metrics.height / 2);
    if (Math.min(topDistance, bottomDistance) > 16) return null;
    return topDistance < bottomDistance ? -1 : 1;
}

function projectToRulerEdge(point, edge) {
    const metrics = getRulerMetrics();
    const local = getRulerLocalPoint(point);
    const x = Math.max(-metrics.length / 2, Math.min(metrics.length / 2, local.x));
    const y = edge * metrics.height / 2;
    const cosine = Math.cos(ruler.angle);
    const sine = Math.sin(ruler.angle);
    const canvasX = ruler.x * metrics.width + x * cosine - y * sine;
    const canvasY = ruler.y * notebookCanvas.clientHeight + x * sine + y * cosine;
    return {
        x: Math.max(0, Math.min(1, canvasX / metrics.width)),
        y: Math.max(0, Math.min(1, canvasY / notebookCanvas.clientHeight))
    };
}

function drawRuler() {
    const metrics = getRulerMetrics();
    const centerX = ruler.x * metrics.width;
    const centerY = ruler.y * notebookCanvas.clientHeight;
    const halfLength = metrics.length / 2;
    const halfHeight = metrics.height / 2;

    notebookContext.save();
    notebookContext.translate(centerX, centerY);
    notebookContext.rotate(ruler.angle);
    notebookContext.globalCompositeOperation = "source-over";
    notebookContext.fillStyle = "rgba(255, 242, 194, 0.9)";
    notebookContext.strokeStyle = "#9c8553";
    notebookContext.lineWidth = 1.5;
    notebookContext.fillRect(-halfLength, -halfHeight, metrics.length, metrics.height);
    notebookContext.strokeRect(-halfLength, -halfHeight, metrics.length, metrics.height);
    notebookContext.beginPath();
    for (let mark = 0; mark <= Math.floor(metrics.length / 10); mark += 1) {
        const x = -halfLength + mark * 10;
        const major = mark % 5 === 0;
        notebookContext.moveTo(x, -halfHeight);
        notebookContext.lineTo(x, -halfHeight + (major ? 18 : 9));
        if (major) {
            notebookContext.fillStyle = "#6e624d";
            notebookContext.font = "10px sans-serif";
            notebookContext.fillText(String(mark / 5), x + 2, halfHeight - 5);
        }
    }
    notebookContext.stroke();

    const handleX = halfLength;
    const handleY = -halfHeight - 17;
    notebookContext.beginPath();
    notebookContext.arc(handleX, handleY, 8, 0, Math.PI * 2);
    notebookContext.fillStyle = "#c17d98";
    notebookContext.fill();
    notebookContext.strokeStyle = "#fffefa";
    notebookContext.lineWidth = 2;
    notebookContext.stroke();
    notebookContext.restore();
}

function startRulerInteraction(event, point) {
    if (!ruler) return;
    const local = getRulerLocalPoint(point);
    const metrics = getRulerMetrics();
    const handleX = metrics.length / 2;
    const handleY = -metrics.height / 2 - 17;
    const onRotateHandle = Math.hypot(local.x - handleX, local.y - handleY) <= 22;
    const onRuler = Math.abs(local.x) <= handleX + 10 &&
        Math.abs(local.y) <= metrics.height / 2 + 10;
    if (!onRotateHandle && !onRuler) return;

    event.preventDefault();
    notebookCanvas.setPointerCapture(event.pointerId);
    activeNotebookPointerId = event.pointerId;
    if (onRotateHandle) {
        rulerInteraction = "rotate";
    } else {
        rulerInteraction = "move";
        const pointerX = point.x * metrics.width;
        const pointerY = point.y * notebookCanvas.clientHeight;
        ruler.pointerOffsetX = ruler.x * metrics.width - pointerX;
        ruler.pointerOffsetY = ruler.y * notebookCanvas.clientHeight - pointerY;
    }
}

function updateRulerInteraction(event) {
    if (!rulerInteraction) return;
    const point = notebookPoint(event);
    const metrics = getRulerMetrics();
    if (rulerInteraction === "move") {
        ruler.x = Math.max(
            0.04,
            Math.min(0.96, (point.x * metrics.width + ruler.pointerOffsetX) / metrics.width)
        );
        ruler.y = Math.max(
            0.08,
            Math.min(0.92, (
                point.y * notebookCanvas.clientHeight + ruler.pointerOffsetY
            ) / notebookCanvas.clientHeight)
        );
        return;
    }

    const pointerX = point.x * metrics.width;
    const pointerY = point.y * notebookCanvas.clientHeight;
    const centerX = ruler.x * metrics.width;
    const centerY = ruler.y * notebookCanvas.clientHeight;
    const handleLocalAngle = Math.atan2(-metrics.height / 2 - 17, metrics.length / 2);
    ruler.angle = Math.atan2(pointerY - centerY, pointerX - centerX) - handleLocalAngle;
}

function notebookPoint(event) {
    const rect = notebookCanvas.getBoundingClientRect();
    return {
        x: Math.max(0, Math.min(1, (event.clientX - rect.left) / rect.width)),
        y: Math.max(0, Math.min(1, (event.clientY - rect.top) / rect.height))
    };
}

function startNotebookStroke(event) {
    if (
        activeNotebookPointerId !== null ||
        !event.isPrimary ||
        (event.pointerType === "mouse" && event.button !== 0)
    ) return;
    const point = notebookPoint(event);

    if (selectedNotebookTool === "ruler") {
        startRulerInteraction(event, point);
        return;
    }

    event.preventDefault();
    notebookCanvas.setPointerCapture(event.pointerId);
    activeNotebookPointerId = event.pointerId;
    if (selectedNotebookTool === "table") {
        const rows = Number(document.getElementById("tableRows").value);
        const columns = Number(document.getElementById("tableColumns").value);
        if (
            !Number.isInteger(rows) || rows < 1 || rows > 12 ||
            !Number.isInteger(columns) || columns < 1 || columns > 12
        ) {
            showMessage("表格列數與欄數請設定為 1 至 12。");
            return;
        }
        activeInteraction = "table";
        activeStroke = {
            type: "table",
            x: point.x,
            y: point.y,
            startX: point.x,
            startY: point.y,
            width: 0,
            height: 0,
            rows,
            columns,
            color: selectedPenColor,
            lineWidth: selectedBrushSize / notebookCanvas.clientWidth
        };
        redrawNotebook();
        return;
    }

    const rulerEdge = selectedNotebookTool === "pen" ? getRulerEdge(point) : null;
    if (rulerEdge) {
        const start = projectToRulerEdge(point, rulerEdge);
        activeInteraction = "ruler-line";
        activeStroke = {
            type: "line",
            tool: "pen",
            color: selectedPenColor,
            lineWidth: selectedBrushSize / notebookCanvas.clientWidth,
            points: [start, start],
            rulerEdge
        };
    } else {
        activeInteraction = "stroke";
        activeStroke = {
            type: "stroke",
            tool: selectedNotebookTool === "eraser" ? "eraser" : "pen",
            color: selectedPenColor,
            lineWidth: (
                selectedBrushSize * (selectedNotebookTool === "eraser" ? 3 : 1)
            ) / notebookCanvas.clientWidth,
            points: [point]
        };
    }
    redrawNotebook();
}

function continueNotebookStroke(event) {
    if (event.pointerId !== activeNotebookPointerId) return;
    if (rulerInteraction) {
        event.preventDefault();
        updateRulerInteraction(event);
        redrawNotebook();
        return;
    }
    if (!activeStroke) return;
    event.preventDefault();
    const point = notebookPoint(event);
    if (activeInteraction === "table") {
        const startX = activeStroke.startX;
        const startY = activeStroke.startY;
        activeStroke.x = Math.min(startX, point.x);
        activeStroke.y = Math.min(startY, point.y);
        activeStroke.width = Math.abs(point.x - startX);
        activeStroke.height = Math.abs(point.y - startY);
    } else if (activeInteraction === "ruler-line") {
        activeStroke.points[1] = projectToRulerEdge(point, activeStroke.rulerEdge);
    } else {
        activeStroke.points.push(point);
    }
    redrawNotebook();
}

function finishNotebookStroke(event) {
    if (event.pointerId !== activeNotebookPointerId) return;
    activeNotebookPointerId = null;
    if (rulerInteraction) {
        event.preventDefault();
        rulerInteraction = null;
        redrawNotebook();
        return;
    }
    if (!activeStroke) return;
    event.preventDefault();
    const finishedStroke = activeStroke;
    activeStroke = null;
    activeInteraction = null;
    const shouldSave = finishedStroke.type === "table"
        ? finishedStroke.width * notebookCanvas.clientWidth >= 8 &&
            finishedStroke.height * notebookCanvas.clientHeight >= 8
        : finishedStroke.type === "line"
            ? finishedStroke.points.length > 1 &&
                Math.hypot(
                    (finishedStroke.points[1].x - finishedStroke.points[0].x) *
                        notebookCanvas.clientWidth,
                    (finishedStroke.points[1].y - finishedStroke.points[0].y) *
                        notebookCanvas.clientHeight
                ) >= 2
            : finishedStroke.points.length > 0;
    if (shouldSave) {
        recordNotebookObject(finishedStroke);
    }
    redrawNotebook();
}

function closeRuler() {
    ruler = null;
    rulerInteraction = null;
    document.getElementById("closeRulerBtn").classList.add("hidden");
    if (selectedNotebookTool === "ruler") {
        setNotebookTool("pen");
    } else {
        redrawNotebook();
    }
}

function renderHints(hints) {
    const hintArea = document.getElementById("hintArea");
    const hintList = document.getElementById("hintList");
    hintList.replaceChildren();

    hints.forEach(function (entry) {
        const item = document.createElement("div");
        item.className = "hint-item";
        item.textContent = `提示 ${entry.hint_number}：${entry.hint}`;
        hintList.appendChild(item);
    });
    hintArea.classList.toggle("hidden", hints.length === 0);
}

function renderResult(result) {
    const resultArea = document.getElementById("resultArea");
    resultArea.replaceChildren();
    resultArea.classList.remove("hidden", "success", "error");
    resultArea.classList.add("success");

    const heading = document.createElement("h3");
    heading.textContent = result.status === "skipped"
        ? "本題已跳過，以下是正確答案與解說。"
        : "答對了！恭喜破解本題！";
    const answer = document.createElement("p");
    answer.textContent = `正確答案：${result.answer}`;
    const explanation = document.createElement("p");
    explanation.textContent = `解題說明：${result.explanation}`;
    const score = document.createElement("p");
    score.textContent = `本題獲得：${formatScore(result.level_score)} 分`;
    const total = document.createElement("p");
    total.textContent = `目前累積：${formatScore(result.total_score)} 分`;
    resultArea.append(heading, answer, explanation, score, total);
}

function renderGame(game) {
    const previousKey = currentRoundKey;
    currentGame = game;
    selectedGameMode = game.mode;
    currentRoundKey = `${game.game_id}|${game.level}|${game.puzzle.title}|${game.puzzle.question || ""}`;
    hideContentSections();
    gameSection.classList.remove("hidden");

    document.getElementById("gameModeLabel").textContent =
        `✦ ${modeLabel(game.mode)} · CURRENT CHALLENGE`;
    document.getElementById("levelLabel").textContent = game.level_label;
    document.getElementById("totalScoreLabel").textContent =
        `累積分數：${formatScore(game.total_score)}`;
    document.getElementById("progressText").textContent = game.progress_label;
    document.querySelector(".progress-track").setAttribute(
        "aria-valuenow",
        String(game.progress_percent)
    );
    document.getElementById("progressBar").style.width = `${game.progress_percent}%`;
    document.getElementById("puzzleTitle").textContent = game.puzzle.title;
    document.getElementById("puzzleIntroduction").textContent = game.puzzle.introduction;
    document.getElementById("roundScoreLabel").textContent =
        formatScore(game.current_level_score);
    document.getElementById("scoreRuleText").textContent =
        game.mode === "general"
            ? "（依提示使用數量套用 100%、95%、80%、70% 倍率）"
            : game.mode === "infinite"
                ? "（答對固定 25 分；提示會影響下一題難度）"
                : "（答對固定 25 分；競賽不開放提示）";

    const warningPanel = document.getElementById("warningPanel");
    const roundContent = document.getElementById("roundContent");
    const warningPending = game.phase === "awaiting_warning";
    warningPanel.classList.toggle("hidden", !warningPending);
    roundContent.classList.toggle("hidden", warningPending);
    document.getElementById("warningText").textContent =
        game.puzzle.content_warning || "";

    if (!warningPending) {
        document.getElementById("puzzleQuestion").textContent =
            game.puzzle.question || "";
        setCipherReference(game.puzzle.letter_number_mapping);
        renderHints(game.revealed_hints || []);
    }

    if (previousKey !== currentRoundKey) {
        document.getElementById("answerInput").value = "";
        document.getElementById("reportCategory").value = "";
        document.getElementById("reportDetails").value = "";
        reportForm.classList.add("hidden");
        document.getElementById("reportThanks").classList.add("hidden");
    }
    if (previousKey !== currentRoundKey || !notebookKey) {
        loadNotebook(game);
    }

    const resultArea = document.getElementById("resultArea");
    if (game.result) {
        renderResult(game.result);
    } else {
        resultArea.replaceChildren();
        resultArea.classList.add("hidden");
        resultArea.classList.remove("success", "error");
    }

    const isSolved = game.phase === "solved";
    answerBtn.disabled = isSolved || warningPending;
    hintBtn.classList.toggle("hidden", !game.allow_hints);
    hintBtn.disabled = !game.allow_hints || isSolved || warningPending || game.hints_used >= 3;
    hintBtn.textContent = game.hints_used >= 3
        ? "提示已用完"
        : game.hints_used > 0
            ? "索取下一個提示"
            : "索取提示";
    nextLevelBtn.classList.toggle("hidden", !isSolved);
    nextLevelBtn.textContent = game.mode === "general" ? "下一題" : "下一題";
    skipLevelBtn.classList.toggle("hidden", isSolved || warningPending);
    reportProblemBtn.disabled = Boolean(game.report_submitted);
    reportProblemBtn.textContent = game.report_submitted ? "已回報問題" : "回報問題";
    if (game.report_submitted) {
        reportForm.classList.remove("hidden");
        document.getElementById("reportThanks").classList.remove("hidden");
        submitReportBtn.disabled = true;
    } else {
        submitReportBtn.disabled = false;
    }
    startCompetitionTimer(game);
}

function renderSummary(summary) {
    renderedSummaryGameId = summary.game_id;
    const latestResultArea = document.getElementById("finalAnswerArea");
    latestResultArea.replaceChildren();
    if (summary.latest_result) {
        latestResultArea.classList.remove("hidden");
        const heading = document.createElement("h3");
        heading.textContent = "最後一關已破解";
        const answer = document.createElement("p");
        answer.textContent = `正確答案：${summary.latest_result.answer}`;
        const explanation = document.createElement("p");
        explanation.textContent = `解題說明：${summary.latest_result.explanation}`;
        const score = document.createElement("p");
        score.textContent = `本題獲得：${formatScore(summary.latest_result.level_score)} 分`;
        latestResultArea.append(heading, answer, explanation, score);
    } else {
        latestResultArea.classList.add("hidden");
    }

    document.getElementById("finalScore").textContent = formatScore(summary.total_score);
    document.getElementById("maximumScore").textContent =
        summary.maximum_score === null
            ? "本模式無固定滿分"
            : `滿分 ${summary.maximum_score} 分`;
    document.getElementById("completedCount").textContent =
        summary.mode === "general"
            ? `${summary.completed_levels} / ${summary.total_questions}`
            : summary.answered_count;
    document.getElementById("correctCount").textContent =
        summary.correct_count;
    document.getElementById("totalHints").textContent = summary.total_hint_uses;
    document.getElementById("scoreRate").textContent =
        summary.mode === "competition"
            ? `${summary.accuracy}%`
            : `${summary.score_rate}%`;
    document.getElementById("scoreRateLabel").textContent =
        summary.mode === "competition" ? "正確率" : "得分率";
    const skippedCount = summary.skipped_count || 0;
    const detailLines = [
        `完成題數：${summary.total_questions}`,
        `跳過：${skippedCount}`,
        `未完成：${summary.unfinished_count || 0}`,
        `遊玩時間：${summary.duration_seconds} 秒`
    ];
    if (summary.mode === "infinite") {
        const difficultySummary = Object.entries(summary.difficulty_counts || {})
            .map(function (entry) {
                return `${entry[0]} ${entry[1]} 題`;
            })
            .join("、");
        detailLines.push(`各難度出題：${difficultySummary || "尚無紀錄"}`);
        detailLines.push(`達成分數：${formatScore(summary.total_score)} / 500`);
    }
    if (summary.mode === "competition") {
        detailLines.push(`開始：${new Date(summary.competition_started_at).toLocaleString()}`);
        detailLines.push(`結束：${new Date(summary.competition_ended_at).toLocaleString()}`);
    }
    document.getElementById("summaryModeDetails").textContent = detailLines.join("　·　");
    document.querySelector(".summary-intro").textContent =
        `${modeLabel(summary.mode)}完成：答對 ${summary.correct_count} 題、跳過 ${skippedCount} 題，`
        + `遊玩 ${summary.duration_seconds} 秒。`;

    const scoresList = document.getElementById("roundScoresList");
    scoresList.replaceChildren();
    summary.round_scores.forEach(function (round) {
        const card = document.createElement("div");
        card.className = "round-score-card";
        card.classList.add(`status-${round.status}`);
        const level = document.createElement("span");
        const statusText = {
            solved: "答對",
            skipped: "已跳過",
            unfinished: "未完成"
        }[round.status] || "完成";
        level.textContent = `第 ${round.level} 題・${statusText}`
            + (round.difficulty ? `・${round.difficulty}` : "");
        const score = document.createElement("strong");
        score.textContent = `${formatScore(round.score)} 分`;
        card.append(level, score);
        scoresList.appendChild(card);
    });

    document.getElementById("summarySection").querySelector("h2").textContent =
        `${modeLabel(summary.mode)}完成！`;
    const optIn = document.getElementById("shareScoreCheckbox");
    optIn.checked = false;
    document.getElementById("leaderboardNickname").value = "";
    document.getElementById("submitLeaderboardBtn").disabled = true;
    document.getElementById("leaderboardSubmitStatus").textContent = "";
    const leaderboardPanel = document.getElementById("summaryLeaderboard");
    leaderboardPanel.classList.toggle("hidden", !currentGame || currentGame.phase !== "finished");
    hideContentSections();
    summarySection.classList.remove("hidden");
    stopCompetitionTimer();
    saveFinishedGame(summary);
}

function applyGame(game) {
    restoredGame = game;
    currentGame = game;
    selectedGameMode = game.mode;
    updateContinueGameButton();
    if (game.phase === "finished") {
        if (currentNavigationScreen !== "summary") {
            writeNavigationEntry("summary", {
                replace: currentNavigationScreen === "game",
                mode: game.mode
            });
        }
        currentGame = game;
        renderSummary(game.summary);
    } else {
        if (currentNavigationScreen !== "game") {
            writeNavigationEntry("game", {mode: game.mode});
        }
        renderGame(game);
    }
}

function updateContinueGameButton() {
    continueGameBtn.classList.toggle("hidden", !restoredGame);
    if (restoredGame) {
        continueGameBtn.textContent = restoredGame.phase === "finished"
            ? "查看上次結算"
            : "繼續上次冒險";
    }
}

function openSettings() {
    openSettingsForMode("general");
}

function returnHome() {
    if (currentGame) {
        restoredGame = currentGame;
        updateContinueGameButton();
    }
    showHome();
}

async function continueGame() {
    continueGameBtn.disabled = true;
    try {
        const data = await requestJson("/game_state");
        if (data.game) {
            applyGame(data.game);
        } else {
            restoredGame = null;
            updateContinueGameButton();
            showMessage("目前沒有可以繼續的遊戲，請開始新冒險。");
        }
    } catch (error) {
        showMessage(error.message);
    } finally {
        continueGameBtn.disabled = false;
    }
}

async function startGame() {
    showMessage("");
    startGameBtn.disabled = true;
    startGameBtn.textContent = "正在準備第一關……";
    try {
        const data = await postJson("/start_game", {
            mode: selectedGameMode,
            puzzle_type: document.getElementById("puzzleType").value,
            difficulty: document.getElementById("difficulty").value,
            generation_mode: document.getElementById("generationMode").value,
            total_levels: Number(document.getElementById("roundCount").value),
            extra_requirements: document.getElementById("extraRequirements").value
        });
        applyGame(data.game);
    } catch (error) {
        const roundContent = document.getElementById("roundContent");
        if (roundContent) roundContent.classList.add("hidden");
        showMessage(error.message);
    } finally {
        startGameBtn.disabled = false;
        updateSettingsForMode(selectedGameMode);
    }
}

async function continuePuzzle() {
    showMessage("");
    continuePuzzleBtn.disabled = true;
    try {
        const data = await postJson("/continue_puzzle");
        applyGame(data.game);
    } catch (error) {
        showMessage(error.message);
    } finally {
        continuePuzzleBtn.disabled = false;
    }
}

async function skipPuzzle() {
    showMessage("");
    skipPuzzleBtn.disabled = true;
    skipPuzzleBtn.textContent = "正在重新出題……";
    try {
        const data = await postJson("/skip_puzzle");
        applyGame(data.game);
    } catch (error) {
        if (!(await refreshExpiredCompetition(error))) showMessage(error.message);
    } finally {
        skipPuzzleBtn.disabled = false;
        skipPuzzleBtn.textContent = "跳過並重新出題";
    }
}

async function skipCurrentLevel() {
    if (!currentGame || !window.confirm("確定要跳過這一題嗎？本關將以 0 分結算。")) {
        return;
    }

    showMessage("");
    skipLevelBtn.disabled = true;
    skipLevelBtn.textContent = "正在結算本題……";
    try {
        const data = await postJson("/skip_level", {
            game_id: currentGame.game_id,
            level: currentGame.level,
            version: currentGame.version
        });
        if (data.puzzle_replaced) return;
        applyGame(data.game);
        if (data.game.phase === "finished") {
            showMessage("競賽時間已結束，已進入結算。");
        } else {
            showMessage("本題已跳過；請查看正確答案與解說，再按「下一題」繼續。");
        }
    } catch (error) {
        if (!(await refreshExpiredCompetition(error))) showMessage(error.message);
    } finally {
        skipLevelBtn.disabled = false;
        skipLevelBtn.textContent = "跳過此題";
    }
}

function toggleReportForm() {
    if (currentGame && currentGame.report_submitted) {
        reportForm.classList.remove("hidden");
        document.getElementById("reportThanks").classList.remove("hidden");
        return;
    }
    reportForm.classList.toggle("hidden");
}

async function submitReport(event) {
    event.preventDefault();
    if (!currentGame || currentGame.report_submitted) return;

    showMessage("");
    submitReportBtn.disabled = true;
    submitReportBtn.textContent = "正在送出……";
    try {
        const data = await postJson("/report_problem", {
            category: document.getElementById("reportCategory").value,
            details: document.getElementById("reportDetails").value
        });
        if (data.operation_cancelled) return;
        applyGame(data.game);
        document.getElementById("reportThanks").classList.remove("hidden");
    } catch (error) {
        showMessage(error.message);
    } finally {
        submitReportBtn.textContent = "送出回報";
        if (currentGame && !currentGame.report_submitted) {
            submitReportBtn.disabled = false;
        }
    }
}

async function checkAnswer() {
    const answer = document.getElementById("answerInput").value.trim();
    if (!answer) {
        showMessage("請先輸入你的答案！");
        return;
    }

    showMessage("");
    answerBtn.disabled = true;
    answerBtn.textContent = "確認中……";
    try {
        const data = await postJson("/check_answer", {answer});
        if (data.puzzle_replaced) return;
        applyGame(data.game);
        if (!data.correct) {
            showMessage(data.message);
            document.getElementById("answerInput").focus();
        }
    } catch (error) {
        showMessage(error.message);
    } finally {
        answerBtn.textContent = "確認答案";
        if (currentGame && currentGame.phase === "question") {
            answerBtn.disabled = false;
        }
    }
}

async function getHint() {
    if (!currentGame || currentGame.hints_used >= 3) return;
    const hintNumber = currentGame.hints_used + 1;
    showMessage("");
    hintBtn.disabled = true;
    hintBtn.textContent = "取得提示中……";
    try {
        const data = await postJson("/hint", {hint_number: hintNumber});
        applyGame(data.game);
    } catch (error) {
        showMessage(error.message);
    } finally {
        if (currentGame && currentGame.phase === "question") {
            hintBtn.disabled = currentGame.hints_used >= 3;
            hintBtn.textContent = currentGame.hints_used >= 3
                ? "提示已用完"
                : currentGame.hints_used > 0
                    ? "索取下一個提示"
                    : "索取提示";
        }
    }
}

async function nextLevel() {
    showMessage("");
    nextLevelBtn.disabled = true;
    nextLevelBtn.textContent = "正在生成下一題……";
    try {
        const data = await postJson("/next_level");
        applyGame(data.game);
    } catch (error) {
        if (!(await refreshExpiredCompetition(error))) showMessage(error.message);
    } finally {
        nextLevelBtn.disabled = false;
        nextLevelBtn.textContent = "下一題";
    }
}

async function refreshExpiredCompetition(originalError) {
    if (!currentGame || currentGame.mode !== "competition") return false;
    try {
        const data = await requestJson("/game_state");
        if (data.game && data.game.phase === "finished") {
            applyGame(data.game);
            return true;
        }
    } catch (error) {
        showMessage(error.message || originalError.message);
        return true;
    }
    return false;
}

async function restartGame() {
    showMessage("");
    restartBtn.disabled = true;
    try {
        await postJson("/restart");
        if (currentGame) clearNotesForGame(currentGame.game_id);
        currentGame = null;
        restoredGame = null;
        updateContinueGameButton();
        currentRoundKey = null;
        document.getElementById("puzzleType").value = "混合推理";
        document.getElementById("difficulty").value = "中等";
        document.getElementById("generationMode").value = "混合";
        document.getElementById("roundCount").value = "10";
        document.getElementById("extraRequirements").value = "";
        document.getElementById("answerInput").value = "";
        document.getElementById("hintList").replaceChildren();
        document.getElementById("resultArea").replaceChildren();
        document.getElementById("roundScoresList").replaceChildren();
        writeNavigationEntry("settings", {
            replace: true,
            mode: selectedGameMode
        });
        showNavigationScreen("settings", {mode: selectedGameMode});
    } catch (error) {
        showMessage(error.message);
    } finally {
        restartBtn.disabled = false;
    }
}

function stopCompetitionTimer() {
    if (competitionTimerHandle !== null) {
        window.clearInterval(competitionTimerHandle);
        competitionTimerHandle = null;
    }
    document.getElementById("timerLabel").classList.add("hidden");
}

function startCompetitionTimer(game) {
    stopCompetitionTimer();
    if (game.mode !== "competition" || game.phase === "finished" || !game.deadline) {
        return;
    }

    const timerLabel = document.getElementById("timerLabel");
    timerLabel.classList.remove("hidden");
    const remainingAtSync = Math.max(0, Number(game.remaining_seconds) || 0);
    const syncStartedAt = performance.now();
    const updateTimer = async function () {
        const elapsed = (performance.now() - syncStartedAt) / 1000;
        const remaining = Math.max(0, Math.ceil(remainingAtSync - elapsed));
        const minutes = Math.floor(remaining / 60);
        const seconds = remaining % 60;
        timerLabel.textContent =
            `剩餘時間 ${String(minutes).padStart(2, "0")}:${String(seconds).padStart(2, "0")}`;
        if (remaining === 0 && !competitionSyncInFlight) {
            competitionSyncInFlight = true;
            answerBtn.disabled = true;
            skipLevelBtn.disabled = true;
            try {
                const data = await requestJson("/game_state");
                if (data.game) applyGame(data.game);
            } catch (error) {
                showMessage(error.message);
            } finally {
                competitionSyncInFlight = false;
            }
        }
    };
    updateTimer();
    competitionTimerHandle = window.setInterval(updateTimer, 1000);
}

function loadLocalHistory() {
    try {
        const saved = JSON.parse(localStorage.getItem(HISTORY_STORAGE_KEY) || "[]");
        if (!Array.isArray(saved)) throw new Error("本機紀錄格式錯誤。");
        return saved.filter(function (record) {
            return record && typeof record.game_id === "string" &&
                GAME_MODE_LABELS[record.mode];
        });
    } catch (error) {
        showMessage("無法讀取本機成績紀錄；請確認瀏覽器儲存空間可用。");
        return [];
    }
}

const GAME_MODE_LABELS = {
    general: "一般遊玩",
    infinite: "無限模式",
    competition: "競賽模式"
};

function saveFinishedGame(summary) {
    try {
        const savedRecords = loadLocalHistory();
        if (savedRecords.some(function (record) {
            return record.game_id === summary.game_id;
        })) return;

        savedRecords.push({
            ...summary,
            saved_at: new Date().toISOString()
        });
        localStorage.setItem(HISTORY_STORAGE_KEY, JSON.stringify(savedRecords));
    } catch (error) {
        showMessage("遊戲已完成，但無法儲存本機紀錄；請檢查瀏覽器儲存空間。");
    }
}

function makeElement(tag, className, text) {
    const element = document.createElement(tag);
    if (className) element.className = className;
    if (text !== undefined) element.textContent = text;
    return element;
}

function renderStatistics() {
    const records = loadLocalHistory();
    const mode = document.getElementById("historyModeFilter").value;
    const sortOrder = document.getElementById("historySortOrder").value;
    const filtered = records.filter(function (record) {
        return mode === "all" || record.mode === mode;
    });
    filtered.sort(function (left, right) {
        const difference = Date.parse(left.completed_at) - Date.parse(right.completed_at);
        return sortOrder === "oldest" ? difference : -difference;
    });

    const totalScore = filtered.reduce(function (sum, record) {
        return sum + Number(record.total_score || 0);
    }, 0);
    const correct = filtered.reduce(function (sum, record) {
        return sum + Number(record.correct_count || 0);
    }, 0);
    const overview = document.getElementById("statisticsOverview");
    overview.replaceChildren();
    [
        ["遊戲場次", filtered.length],
        ["累積得分", formatScore(totalScore)],
        ["答對題數", correct]
    ].forEach(function (item) {
        const card = makeElement("div", "statistics-stat");
        card.append(makeElement("span", "", item[0]), makeElement("strong", "", item[1]));
        overview.appendChild(card);
    });

    renderScoreChart(filtered);
    renderModeChart(records);
    const list = document.getElementById("historyList");
    list.replaceChildren();
    if (!filtered.length) {
        list.appendChild(makeElement("p", "empty-state", "目前沒有符合條件的本機遊戲紀錄。"));
    } else {
        filtered.forEach(function (record) {
            const button = makeElement("button", "history-record");
            button.type = "button";
            button.append(
                makeElement("strong", "", GAME_MODE_LABELS[record.mode]),
                makeElement("span", "", new Date(record.completed_at).toLocaleString()),
                makeElement(
                    "span",
                    "",
                    `總分 ${formatScore(record.total_score)}`
                        + (record.maximum_score === null
                            ? ""
                            : ` / ${record.maximum_score}`)
                ),
                makeElement(
                    "small",
                    "",
                    `${record.correct_count} 題答對・${record.total_hint_uses} 次提示`
                )
            );
            button.addEventListener("click", function () {
                renderHistoryDetail(record);
            });
            list.appendChild(button);
        });
    }
}

function renderScoreChart(records) {
    const chart = document.getElementById("scoreChart");
    chart.replaceChildren();
    const latest = records.slice().sort(function (left, right) {
        return Date.parse(left.completed_at) - Date.parse(right.completed_at);
    }).slice(-8);
    if (!latest.length) {
        chart.appendChild(makeElement("p", "empty-state", "完成遊戲後會在這裡顯示分數趨勢。"));
        return;
    }
    const max = Math.max(
        1,
        ...latest.map(function (record) {
            return Number(record.maximum_score) || Number(record.total_score) || 1;
        })
    );
    latest.forEach(function (record) {
        const item = makeElement("div", "score-chart-item");
        const bar = makeElement("div", "score-chart-bar");
        const value = Number(record.total_score) || 0;
        bar.style.width = `${Math.max(3, value / max * 100)}%`;
        bar.appendChild(makeElement("span", "", formatScore(value)));
        item.append(
            makeElement("small", "", GAME_MODE_LABELS[record.mode]),
            bar
        );
        chart.appendChild(item);
    });
}

function renderModeChart(records) {
    const chart = document.getElementById("modeChart");
    chart.replaceChildren();
    Object.keys(GAME_MODE_LABELS).forEach(function (mode) {
        const count = records.filter(function (record) {
            return record.mode === mode;
        }).length;
        const row = makeElement("div", "mode-chart-row");
        row.append(
            makeElement("span", "", GAME_MODE_LABELS[mode]),
            makeElement("strong", "", `${count} 場`)
        );
        chart.appendChild(row);
    });
}

function renderHistoryDetail(record) {
    const detail = document.getElementById("historyDetail");
    detail.replaceChildren();
    detail.classList.remove("hidden");
    detail.append(
        makeElement("h4", "", `${GAME_MODE_LABELS[record.mode]}・遊戲詳情`),
        makeElement(
            "p",
            "",
            `${new Date(record.started_at).toLocaleString()} 至 `
                + `${new Date(record.completed_at).toLocaleString()}`
        ),
        makeElement(
            "p",
            "",
            `總分 ${formatScore(record.total_score)}・答對 ${record.correct_count} 題・`
                + `提示 ${record.total_hint_uses} 次・跳過 ${record.skipped_count} 題`
        )
    );
    (record.round_scores || []).forEach(function (round) {
        const item = makeElement("article", "history-question-detail");
        item.append(
            makeElement(
                "strong",
                "",
                `第 ${round.level} 題・${round.status}・${formatScore(round.score)} 分`
            ),
            makeElement("h5", "", round.title || "謎題"),
            makeElement("p", "", round.question || "此紀錄沒有保存題目文字。"),
            makeElement(
                "small",
                "",
                `${round.difficulty || ""}・提示 ${round.hints_used || 0} 次・`
                    + `作答 ${round.attempts || 0} 次`
            )
        );
        detail.appendChild(item);
    });
}

function taipeiToday() {
    const parts = new Intl.DateTimeFormat("en-CA", {
        timeZone: "Asia/Taipei",
        year: "numeric",
        month: "2-digit",
        day: "2-digit"
    }).formatToParts(new Date());
    const part = function (type) {
        return parts.find(function (item) { return item.type === type; }).value;
    };
    return `${part("year")}-${part("month")}-${part("day")}`;
}

function renderLeaderboardEntries(container, entries, mine) {
    container.replaceChildren();
    if (!entries.length) {
        container.appendChild(makeElement("p", "empty-state", "目前沒有符合條件的排行榜成績。"));
        return;
    }
    entries.forEach(function (entry, index) {
        const item = makeElement("div", "leaderboard-entry");
        const rank = mine ? entry.played_date : `#${entry.rank || index + 1}`;
        item.append(
            makeElement("strong", "leaderboard-rank", rank),
            makeElement("span", "leaderboard-name", entry.nickname),
            makeElement("strong", "leaderboard-score", `${formatScore(entry.score)} 分`),
            makeElement(
                "small",
                "",
                `${GAME_MODE_LABELS[entry.mode]}・${(entry.duration_ms / 1000).toFixed(1)} 秒`
            )
        );
        container.appendChild(item);
    });
}

async function loadLeaderboard() {
    const dateInput = document.getElementById("leaderboardDate");
    if (!dateInput.value) dateInput.value = taipeiToday();
    const mode = document.getElementById("leaderboardMode").value;
    const status = document.getElementById("leaderboardStatus");
    status.textContent = "正在讀取共用排行榜……";
    try {
        const data = await requestJson(
            `/api/leaderboard?mode=${encodeURIComponent(mode)}&date=${encodeURIComponent(dateInput.value)}`
        );
        renderLeaderboardEntries(
            document.getElementById("leaderboardList"),
            data.entries,
            false
        );
        status.textContent = `${data.date}・${GAME_MODE_LABELS[data.mode]}排行榜`;
    } catch (error) {
        status.textContent = error.message;
        document.getElementById("leaderboardList").replaceChildren();
    }
}

async function loadMyLeaderboardScores() {
    const status = document.getElementById("leaderboardStatus");
    status.textContent = "正在讀取你的提交紀錄……";
    try {
        const data = await requestJson("/api/leaderboard/mine");
        renderLeaderboardEntries(
            document.getElementById("myLeaderboardList"),
            data.entries,
            true
        );
        status.textContent = `找到 ${data.entries.length} 筆此瀏覽器提交的成績。`;
    } catch (error) {
        status.textContent = error.message;
    }
}

async function submitLeaderboardScore() {
    if (!currentGame || currentGame.phase !== "finished") return;
    const nickname = document.getElementById("leaderboardNickname").value.trim();
    const status = document.getElementById("leaderboardSubmitStatus");
    const button = document.getElementById("submitLeaderboardBtn");
    if (!document.getElementById("shareScoreCheckbox").checked) {
        status.textContent = "請先勾選同意提交成績。";
        return;
    }
    button.disabled = true;
    status.textContent = "正在提交成績……";
    try {
        const data = await postJson("/api/leaderboard", {
            game_id: currentGame.game_id,
            nickname
        });
        status.textContent = data.message;
        await loadMyLeaderboardScores();
    } catch (error) {
        status.textContent = `${error.message} 本機遊戲紀錄仍已保存。`;
        button.disabled = false;
    }
}

async function restoreGame() {
    try {
        const data = await requestJson("/game_state");
        if (data.game) {
            restoredGame = data.game;
            currentGame = data.game;
            updateContinueGameButton();
            if (currentNavigationScreen === "game" || currentNavigationScreen === "summary") {
                const actualScreen = data.game.phase === "finished" ? "summary" : "game";
                if (actualScreen !== currentNavigationScreen) {
                    writeNavigationEntry(actualScreen, {
                        replace: true,
                        mode: data.game.mode
                    });
                }
                if (actualScreen === "summary") {
                    if (renderedSummaryGameId !== data.game.game_id) {
                        renderSummary(data.game.summary);
                    } else {
                        showNavigationScreen("summary");
                    }
                } else if (currentRoundKey !== (
                    `${data.game.game_id}|${data.game.level}|`
                    + `${data.game.puzzle.title}|${data.game.puzzle.question || ""}`
                )) {
                    renderGame(data.game);
                } else {
                    showNavigationScreen("game");
                }
            }
        } else if (currentNavigationScreen === "game" || currentNavigationScreen === "summary") {
            writeNavigationEntry("home", {replace: true});
            showNavigationScreen("home");
        }
    } catch (error) {
        if (currentNavigationScreen === "game" || currentNavigationScreen === "summary") {
            writeNavigationEntry("home", {replace: true});
            showNavigationScreen("home");
        }
        showMessage(error.message);
    }
}

homeStartGameBtn.addEventListener("click", openSettings);
document.querySelectorAll(".mode-entry-card").forEach(function (button) {
    button.addEventListener("click", function () {
        openSettingsForMode(button.dataset.mode);
    });
});
document.getElementById("homeStatisticsBtn").addEventListener("click", openStatistics);
continueGameBtn.addEventListener("click", continueGame);
backHomeBtn.addEventListener("click", returnHome);
document.getElementById("statisticsHomeBtn").addEventListener("click", showHome);
document.getElementById("menuToggleBtn").addEventListener("click", toggleSideNav);
document.getElementById("closeNavBtn").addEventListener("click", closeSideNav);
navBackdrop.addEventListener("click", closeSideNav);
document.getElementById("contactNavBtn").addEventListener("click", openFeedback);
document.getElementById("feedbackBackBtn").addEventListener("click", closeFeedback);
feedbackForm.addEventListener("submit", submitFeedback);
document.querySelectorAll("[data-nav]").forEach(function (button) {
    button.addEventListener("click", function () {
        const destination = button.dataset.nav;
        if (destination === "home") {
            showHome();
        } else if (destination === "statistics") {
            openStatistics();
        } else if (destination === "intro") {
            showHome();
            document.getElementById("homeIntro").scrollIntoView({behavior: "smooth"});
        } else {
            openSettingsForMode(destination);
        }
    });
});
startGameBtn.addEventListener("click", startGame);
document.getElementById("roundCount").addEventListener(
    "input",
    updateGeneralScorePreview
);
answerBtn.addEventListener("click", checkAnswer);
hintBtn.addEventListener("click", getHint);
nextLevelBtn.addEventListener("click", nextLevel);
continuePuzzleBtn.addEventListener("click", continuePuzzle);
skipPuzzleBtn.addEventListener("click", skipPuzzle);
skipLevelBtn.addEventListener("click", skipCurrentLevel);
reportProblemBtn.addEventListener("click", toggleReportForm);
document.getElementById("cancelReportBtn").addEventListener("click", function () {
    reportForm.classList.add("hidden");
});
reportForm.addEventListener("submit", submitReport);
restartBtn.addEventListener("click", restartGame);
document.getElementById("historyModeFilter").addEventListener("change", renderStatistics);
document.getElementById("historySortOrder").addEventListener("change", renderStatistics);
document.getElementById("clearHistoryBtn").addEventListener("click", function () {
    if (!window.confirm("確定清除這台裝置保存的所有遊戲紀錄？此操作無法復原。")) return;
    try {
        localStorage.removeItem(HISTORY_STORAGE_KEY);
        document.getElementById("historyDetail").classList.add("hidden");
        renderStatistics();
    } catch (error) {
        showMessage("無法清除本機紀錄，請檢查瀏覽器儲存設定。");
    }
});
document.getElementById("loadLeaderboardBtn").addEventListener("click", loadLeaderboard);
document.getElementById("loadMyScoresBtn").addEventListener("click", loadMyLeaderboardScores);
document.getElementById("shareScoreCheckbox").addEventListener("change", function (event) {
    document.getElementById("submitLeaderboardBtn").disabled = !event.target.checked;
});
document.getElementById("submitLeaderboardBtn").addEventListener(
    "click",
    submitLeaderboardScore
);
document.querySelectorAll(".notebook-tools [data-tool]").forEach(function (button) {
    button.addEventListener("click", function () {
        setNotebookTool(button.dataset.tool);
    });
});
document.querySelectorAll(".color-swatch").forEach(function (button) {
    button.addEventListener("click", function () {
        setNotebookColor(button.dataset.color);
    });
});
document.getElementById("customPenColor").addEventListener("input", function (event) {
    setNotebookColor(event.target.value);
});
document.getElementById("brushSize").addEventListener("input", updateBrushSize);
document.getElementById("undoNotesBtn").addEventListener("click", undoNotebook);
document.getElementById("redoNotesBtn").addEventListener("click", redoNotebook);
document.getElementById("clearNotesBtn").addEventListener("click", clearCurrentNotebook);
document.getElementById("closeRulerBtn").addEventListener("click", closeRuler);
notebookCanvas.addEventListener("pointerdown", startNotebookStroke);
notebookCanvas.addEventListener("pointermove", continueNotebookStroke);
notebookCanvas.addEventListener("pointerup", finishNotebookStroke);
notebookCanvas.addEventListener("pointercancel", finishNotebookStroke);
notebookCanvas.addEventListener("lostpointercapture", finishNotebookStroke);
window.addEventListener("resize", resizeNotebookCanvas);
document.getElementById("answerInput").addEventListener("keydown", function (event) {
    if (event.key === "Enter") checkAnswer();
});

initializeNavigation();
restoreGame();
