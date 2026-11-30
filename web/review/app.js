import { ReviewPlayback } from "./playback.js?v=2";

const byId = (id) => document.getElementById(id);
const ui = {
  form: byId("analysis-form"),
  source: byId("source"),
  sourceDetail: byId("source-detail"),
  start: byId("range-start"),
  end: byId("range-end"),
  analyze: byId("analyze"),
  openFull: byId("open-full"),
  status: byId("analysis-status"),
  progress: byId("analysis-progress"),
  gateStatus: byId("gate-status"),
  gateActions: byId("gate-actions"),
  gateControls: byId("gate-controls"),
  gateFields: byId("gate-fields"),
  gateBasic: byId("gate-basic"),
  gateAdvanced: byId("gate-advanced"),
  gateRestore: byId("gate-restore"),
  gateDefaults: byId("gate-defaults"),
  gateApply: byId("gate-apply"),
  gateAppliedSummary: byId("gate-applied-summary"),
  gateAppliedValues: byId("gate-applied-values"),
  overlapDemo: byId("overlap-demo"),
  overlapDemoStatus: byId("overlap-demo-status"),
  overlapDemoRun: byId("overlap-demo-run"),
  overlapDemoLive: byId("overlap-demo-live"),
  overlapDemoLiveMissing: byId("overlap-demo-live-missing"),
  overlapDemoRetry: byId("overlap-demo-retry"),
  overlapDemoLiveNote: byId("overlap-demo-live-note"),
  overlapDemoOverview: byId("overlap-demo-overview"),
  overlapDemoCounts: byId("overlap-demo-counts"),
  overlapDemoFilters: byId("overlap-demo-filters"),
  overlapDemoCases: byId("overlap-demo-cases"),
  overlapDemoPreview: byId("overlap-demo-preview"),
  overlapDemoPreviewStatus: byId("overlap-demo-preview-status"),
  overlapDemoPreviewA: byId("overlap-demo-preview-a"),
  overlapDemoPreviewB: byId("overlap-demo-preview-b"),
  overlapDemoClose: byId("overlap-demo-close"),
  empty: byId("timeline-empty"),
  workspace: byId("timeline-workspace"),
  sessionRange: byId("session-range"),
  tracks: byId("tracks"),
  ruler: byId("ruler"),
  scrub: byId("scrub"),
  clock: byId("clock"),
  play: byId("play"),
  playIcon: byId("play-icon"),
  playLabel: byId("play-label"),
  gate: byId("audition-gate"),
  playbackStatus: byId("playback-status"),
  viewRange: byId("view-range"),
  zoomLevel: byId("zoom-level"),
  previousView: byId("previous-view"),
  nextView: byId("next-view"),
  zoomOut: byId("zoom-out"),
  zoomIn: byId("zoom-in"),
  intervalSummary: byId("interval-summary"),
  intervalDetails: byId("interval-details"),
  intervalTrack: byId("interval-track"),
  intervalKind: byId("interval-kind"),
  intervalPages: byId("interval-pages"),
  intervalPageRange: byId("interval-page-range"),
  intervalPrevious: byId("interval-previous"),
  intervalNext: byId("interval-next"),
  intervalEmpty: byId("interval-empty"),
  intervalList: byId("interval-list"),
  transcribe: byId("transcribe"),
  transcriptSummary: byId("transcript-summary"),
  transcriptMethod: byId("transcript-method"),
  overlapStatus: byId("overlap-status"),
  overlapDescription: byId("overlap-description"),
  transcriptWait: byId("transcript-wait"),
  transcriptStatus: byId("transcript-status"),
  transcriptProgress: byId("transcript-progress"),
  transcriptList: byId("transcript-list"),
  transcriptPages: byId("transcript-pages"),
  transcriptPageRange: byId("transcript-page-range"),
  transcriptPrevious: byId("transcript-previous"),
  transcriptNext: byId("transcript-next"),
  filters: byId("track-filters"),
  query: byId("query"),
  queryLabel: byId("transcript-query-label"),
  searchMode: byId("transcript-search-mode"),
  searchRms: byId("transcript-search-rms"),
  searchStatus: byId("transcript-search-status"),
};
const presetButtons = [...document.querySelectorAll("[data-preset]")];
const transcriptPageSize = 100;
const transcriptLeadInSeconds = 0.5;
const cueRelations = {
  primary: "대표 대사", candidate: "문구 겹침 후보", duplicate: "중복 대사", review: "일부 겹침 · 확인 필요",
};
const intervalPageSize = 25;
// Use the shared defaults supplied by the server when available.
const gateParams = [
  ["activityThreshold", "활동 임계값", .1, .95, .05, .2, ""],
  ["dominanceMargin", "우세 차이", 0, .5, .01, .05, ""],
  ["rmsGateDbfs", "최소 RMS", -80, -25, 1, -48, "dBFS"],
  ["fallbackMinScore", "대체 선택 최소값", 0, .95, .05, 0, ""],
  ["offGapFillSeconds", "짧은 무음 채우기", 0, 5, .1, 2, "초"],
  ["minOnSeconds", "최소 활성 길이", 0, 2, .1, .6, "초"],
  ["preRollSeconds", "앞쪽 여유", 0, 1, .05, .1, "초"],
  ["releaseSeconds", "뒤쪽 여유", 0, 1, .05, .25, "초"],
  ["chunkMinutes", "정규화 청크 (0=전체)", 0, 60, 1, 20, "분"],
  ["noisePercentile", "노이즈 퍼센타일", 0, 50, 1, 20, "%"],
  ["activePercentile", "활성 퍼센타일", 50, 100, 1, 95, "%"],
  ["minDynamicRangeDb", "최소 다이내믹 레인지", 0, 40, 1, 12, "dB"],
].map(([key, label, min, max, step, defaultValue, unit]) => ({ key, label, min, max, step, defaultValue, unit }));
const gateModes = { post: "판정 후 적용 (기본)", pre: "정규화 전 적용" };
const fallbackGateDefaults = Object.fromEntries([
  ...gateParams.map(({ key, defaultValue }) => [key, defaultValue]), ["rmsGateMode", "post"],
]);
const gateInputs = new Map();
const trackColors = ["#edc17e", "#7ccfb9", "#91b9ed", "#d8a4c8", "#ccb985", "#afafe9"];
const reviewListeningModel = "gemini-4-hydrogen";
const overlapDemo = { id: null, request: 0, timer: 0, packet: null, preview: null, caseKey: "", scope: "all" };
const state = {
  sources: [],
  sharedReviewId: null,
  sharedLoadError: "",
  preset: "full",
  reviewId: null,
  session: null,
  tracks: [],
  reviewRequest: 0,
  linkLoading: false,
  gateDefaults: fallbackGateDefaults,
  gateApplied: null,
  gateDraft: null,
  gateBusy: false,
  gateError: "",
  intervalPage: 0,
  selectedInterval: null,
  time: 0,
  playing: false,
  starting: false,
  playback: null,
  frame: 0,
  zoom: 1,
  viewStart: 0,
  followPlayhead: true,
  transcript: { status: "idle", segments: [] },
  transcriptTimer: 0,
  transcriptBusy: false,
  transcriptRequest: 0,
  transcriptPage: 0,
  transcriptMatches: null,
  transcriptSearch: {},
  transcriptSearchTimer: 0,
  transcriptSearchRequest: 0,
  followTranscript: true,
  filter: "",
  selectedCue: null,
  visibleCues: [],
  renderedQuery: "",
  activeCue: null,
};

const clamp = (value, min, max) => Math.min(max, Math.max(min, value));
const countFormat = new Intl.NumberFormat("ko-KR");
const measurementFormat = new Intl.NumberFormat("ko-KR", { minimumFractionDigits: 1, maximumFractionDigits: 3 });
const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

function timecode(seconds, milliseconds = false) {
  const total = Math.max(0, Math.round(seconds * 1000));
  const hours = Math.floor(total / 3600000);
  const minutes = Math.floor(total / 60000) % 60;
  const wholeSeconds = Math.floor(total / 1000) % 60;
  const digits = [hours, minutes, wholeSeconds].map((part) => String(part).padStart(2, "0"));
  return digits.join(":") + (milliseconds ? "." + String(total % 1000).padStart(3, "0") : "");
}

function fieldTime(seconds) {
  return timecode(seconds, Math.round(seconds * 1000) % 1000 !== 0);
}

function parseTime(input) {
  const value = input.trim();
  if (/^\d+(?:\.\d{1,3})?$/.test(value)) return Number(value);
  const parts = value.split(":");
  if (
    (parts.length === 2 || parts.length === 3)
    && parts.slice(0, -1).every((part) => /^\d+$/.test(part))
    && /^\d{1,2}(?:\.\d{1,3})?$/.test(parts[parts.length - 1])
    && parts.slice(1).every((part) => Number(part) < 60)
  ) {
    return parts.reduce((sum, part) => sum * 60 + Number(part), 0);
  }
  return NaN;
}

function setStatus(element, message, kind = "") {
  if (element.textContent !== message) element.textContent = message;
  element.dataset.kind = kind;
}

function updateProgress(element, value, show) {
  element.hidden = !show;
  if (Number.isFinite(value)) element.value = clamp(value, 0, 1);
  else element.removeAttribute("value");
}

async function api(endpoint, body) {
  const response = await fetch("/api/review/" + endpoint, body ? {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  } : { cache: "no-store" });
  const result = await response.json().catch(() => null);
  if (!response.ok || !result) {
    throw new Error(result?.error || `서버가 응답하지 않았습니다 (${response.status}).`);
  }
  return result;
}

function selectedSource() {
  return state.sources.find((source) => source.id === ui.source.value);
}

function rangeFor(source, preset) {
  if (preset === "full") return { start: 0, end: source.duration };
  const start = source.label === "미우새" && source.duration >= 58 * 60 ? 27 * 60 : 0;
  return { start, end: Math.min(source.duration, start + 31 * 60) };
}

function matchesRange(session, range) {
  return Math.abs(range.start - session.start) < 0.001
    && Math.abs(range.end - (session.start + session.duration)) < 0.002;
}

function selectPreset(preset, rewrite = true) {
  state.preset = preset;
  const source = selectedSource();
  for (const button of presetButtons) {
    button.disabled = !source;
    button.setAttribute("aria-pressed", String(button.dataset.preset === preset));
  }
  ui.start.disabled = !source;
  ui.end.disabled = !source;
  ui.start.readOnly = preset !== "custom";
  ui.end.readOnly = preset !== "custom";
  ui.analyze.disabled = !source;
  if (source && rewrite) {
    const range = rangeFor(source, preset);
    ui.start.value = fieldTime(range.start);
    ui.end.value = fieldTime(range.end);
  }
  updateSourceDetail();
}

function updateSourceDetail() {
  const source = selectedSource();
  ui.sourceDetail.textContent = source
    ? `${source.tracks.length}개 트랙 · 원본 ${fieldTime(source.duration)}`
    : "";
}

function setReferenceRange(session) {
  if (session.sourceId && state.sources.some((source) => source.id === session.sourceId)) {
    ui.source.value = session.sourceId;
  }
  const source = selectedSource();
  if (!source) return;
  const preset = ["full", "sample"].find((item) => matchesRange(session, rangeFor(source, item)));
  selectPreset(preset || "custom", false);
  ui.start.value = fieldTime(session.start);
  ui.end.value = fieldTime(session.start + session.duration);
}

function drawEmpty(title, detail) {
  ui.empty.replaceChildren();
  const heading = document.createElement("strong");
  heading.textContent = title;
  ui.empty.append(heading);
  if (detail) {
    const content = document.createElement("p");
    content.textContent = detail;
    ui.empty.append(content);
  }
}

function updateUrl(id) {
  const url = new URL(location.href);
  const previous = url.searchParams.get("id");
  if (previous === id) return;
  url.searchParams.set("id", id);
  if (previous) history.pushState(null, "", url);
  else history.replaceState(null, "", url);
}

function reviewMatchesUrl() {
  return state.reviewId === new URL(location.href).searchParams.get("id");
}

function markAnalysisBusy(progress, message = "오디오 RMS 분석 중") {
  const percent = Number.isFinite(progress) ? ` · ${Math.round(progress * 100)}%` : "";
  setStatus(ui.status, (message || "오디오 RMS 분석 중") + percent);
  updateProgress(ui.progress, progress, true);
  ui.analyze.textContent = "다른 구간 분석";
  drawEmpty("오디오를 분석하고 있습니다.", "완료되면 파형과 게이트 구간이 표시됩니다.");
}

function resetTranscript(keepFilters = false) {
  clearTimeout(state.transcriptTimer);
  clearTimeout(state.transcriptSearchTimer);
  state.transcriptRequest++;
  state.transcriptSearchRequest++;
  state.transcriptSearch = {};
  state.transcriptBusy = false;
  state.transcript = { status: "idle", segments: [] };
  state.transcriptPage = 0;
  state.followTranscript = true;
  state.selectedCue = null;
  if (!keepFilters) {
    state.filter = "";
    ui.query.value = "";
    ui.searchMode.value = "cue";
    ui.searchRms.value = "";
  }
}

function clearReview() {
  resetOverlapDemo();
  const playback = state.playback;
  state.playback = null;
  playback?.close();
  state.playing = false;
  state.starting = false;
  cancelAnimationFrame(state.frame);
  state.frame = 0;
  setTransportCaption();
  state.tracks = [];
  state.session = null;
  state.reviewId = null;
  state.time = 0;
  state.zoom = 1;
  state.viewStart = 0;
  state.followPlayhead = true;
  state.gateApplied = null;
  state.gateDraft = null;
  state.gateBusy = false;
  state.gateError = "";
  state.intervalPage = 0;
  state.selectedInterval = null;
  ui.workspace.hidden = true;
  ui.empty.hidden = false;
  ui.openFull.hidden = true;
  ui.sessionRange.textContent = "원본 시간 기준";
  ui.tracks.replaceChildren();
  ui.ruler.replaceChildren();
  showPlaybackStatus("");
  resetTranscript();
  renderGateControls();
  renderFilters();
  renderTranscript();
}

function sameMedia(next) {
  const previous = state.session;
  return previous && (previous.baseId || previous.id) === (next.baseId || next.id)
    && previous.start === next.start && previous.duration === next.duration
    && state.tracks.length === next.tracks.length
    && ["sampleRate", "chunkFrames", "frames", "channels"].every((key) => previous.pcm?.[key] === next.pcm?.[key])
    && state.tracks.every((track, index) => track.id === next.tracks[index].id && track.audioUrl === next.tracks[index].audioUrl);
}

async function loadReview(id, request, { fromLink = false, gateUpdate = false } = {}) {
  let hasWaited = false;
  while (request === state.reviewRequest) {
    const session = await api("session?id=" + encodeURIComponent(id));
    if (request !== state.reviewRequest) return;
    if (session.status === "error") throw new Error(session.error || "오디오 분석에 실패했습니다.");
    if (session.status === "ready") {
      const changed = state.reviewId !== id;
      const reuse = sameMedia(session);
      if (reuse && changed) resetTranscript(true);
      if (!reuse && state.session) clearReview();
      state.reviewId = id;
      if (fromLink && !state.sharedReviewId) setReferenceRange(session);
      if (changed && state.sharedReviewId) state.transcript.status = "loading";
      renderSession(session, reuse);
      if (!gateUpdate && !state.sharedReviewId) {
        const cached = session.cached || (fromLink && !hasWaited);
        setStatus(ui.status, cached ? "저장된 RMS 분석을 불러왔습니다." : "RMS 분석이 준비되었습니다.", "success");
        updateProgress(ui.progress, 1, false);
        ui.analyze.textContent = "RMS 분석";
      }
      if (changed) refreshTranscript(id);
      return session;
    }
    if (state.sharedReviewId) throw new Error("공유 세션이 아직 준비되지 않았습니다.");
    hasWaited = true;
    if (!gateUpdate) markAnalysisBusy(session.progress, session.message);
    await delay(850);
  }
}

function showAnalysisError(error, request) {
  if (request !== state.reviewRequest) return;
  if (state.sharedReviewId) {
    state.sharedLoadError = "공유 리뷰를 불러오지 못했습니다. 페이지를 새로고침해 다시 시도하세요.";
    drawEmpty(state.sharedLoadError, error.message);
    return;
  }
  updateProgress(ui.progress, 0, false);
  ui.analyze.textContent = "RMS 분석";
  setStatus(ui.status, error.message, "error");
  if (!state.session) {
    drawEmpty("분석을 불러오지 못했습니다.", "원본과 범위를 확인하고 구간 분석을 다시 시작하세요.");
  }
}

async function startAnalysis() {
  if (state.sharedReviewId) return;
  const source = selectedSource();
  if (!source) return;
  const { start, end } = state.preset === "custom"
    ? { start: parseTime(ui.start.value), end: parseTime(ui.end.value) }
    : rangeFor(source, state.preset);
  if (!Number.isFinite(start) || !Number.isFinite(end) || start < 0 || start >= end || end > source.duration + 0.0005) {
    setStatus(ui.status, "원본 길이 안에서 시작보다 늦은 종료 시간을 입력하세요. 예 00:27:00", "error");
    return;
  }
  const previousId = state.reviewId;
  const request = ++state.reviewRequest;
  state.linkLoading = false;
  clearReview();
  markAnalysisBusy(0);
  try {
    const result = await api("analyze", { sourceId: source.id, start, end: Math.min(end, source.duration) });
    if (request !== state.reviewRequest) return;
    if (!result.id) throw new Error("새 분석을 열 수 없습니다.");
    updateUrl(result.id);
    await loadReview(result.id, request, { fromLink: Boolean(result.cached) || result.id === previousId });
  } catch (error) {
    showAnalysisError(error, request);
  }
}

function sourceTime(relative = state.time) {
  return (state.session?.start || 0) + relative;
}

function renderSession(session, reuse) {
  const applied = gateSettings(session.gateSettings);
  const compare = reuse && Object.keys(applied).some((key) => applied[key] !== state.gateApplied[key]);
  state.session = session;
  state.selectedInterval = null;
  ui.empty.hidden = true;
  ui.workspace.hidden = false;
  const source = state.sources.find((item) => item.id === session.sourceId);
  ui.openFull.hidden = !source || matchesRange(session, rangeFor(source, "full"));
  const precise = Boolean(state.sharedReviewId);
  ui.sessionRange.textContent = `원본 ${timecode(session.start, precise)} – ${timecode(session.start + session.duration, precise)} · ${session.tracks.length}개 트랙`;
  ui.scrub.max = String(session.duration);
  if (reuse) {
    state.tracks.forEach((track, index) => setTrackIntervals(track, session.tracks[index].enabledIntervals, compare));
  } else {
    state.tracks = session.tracks.map((track, index) => createTrack(track, index));
    ui.tracks.replaceChildren(...state.tracks.map((track) => track.row));
    renderFilters();
  }
  configurePlayback(session);
  configureOverlapDemo(session);
  state.gateApplied = applied;
  state.gateError = "";
  if (state.sharedReviewId) {
    if (session.sourceLabel) {
      byId("review-title").textContent = `${session.sourceLabel} 대사 리뷰`;
      document.title = `${session.sourceLabel} 대사 리뷰 · APPA`;
    }
  } else {
    setGateDraft(state.gateApplied);
    renderAppliedSettings();
  }
  renderIntervalControls();
  renderTranscript();
  drawTimeline();
  updatePlayhead();
}

function gateSettings(settings, defaults = state.gateDefaults) {
  return Object.fromEntries(Object.keys(fallbackGateDefaults).map((key) => [key, settings?.[key] ?? defaults[key]]));
}

function gateDirty() {
  return Boolean(state.gateApplied && state.gateDraft
    && Object.keys(state.gateApplied).some((key) => state.gateDraft[key] !== state.gateApplied[key]));
}

function gateValid() {
  return Object.hasOwn(gateModes, state.gateDraft?.rmsGateMode) && gateParams.every(({ key, min, max }) => {
    const value = state.gateDraft[key];
    return Number.isFinite(value) && value >= min && value <= max;
  });
}

function renderGateControls() {
  const ready = state.gateApplied !== null;
  const dirty = gateDirty();
  const busy = state.gateBusy || state.linkLoading || (ready && !reviewMatchesUrl());
  ui.gateActions.hidden = !ready;
  ui.gateControls.hidden = !ready;
  ui.gateFields.disabled = !ready || busy;
  ui.gateDefaults.disabled = busy;
  ui.gateRestore.hidden = !dirty;
  ui.gateRestore.disabled = busy;
  ui.gateApply.disabled = !ready || !dirty || !gateValid() || busy;
  ui.gateApply.textContent = state.gateBusy ? "적용 중…" : "게이트 적용";
  if (!ready) {
    setStatus(ui.gateStatus, "RMS 분석이 준비되면 게이트를 조정할 수 있습니다.");
  } else if (state.linkLoading) {
    setStatus(ui.gateStatus, "선택한 분석을 여는 중입니다.");
  } else if (state.gateBusy) {
    setStatus(ui.gateStatus, "저장된 RMS에서 구간을 계산 중입니다. 현재 적용값으로 계속 확인할 수 있습니다.");
  } else if (!reviewMatchesUrl()) {
    setStatus(ui.gateStatus, "선택한 분석을 연 뒤 게이트를 조정할 수 있습니다.");
  } else if (state.gateError) {
    setStatus(ui.gateStatus, state.gateError, "error");
  } else if (dirty) {
    setStatus(ui.gateStatus, gateValid()
      ? "변경값이 있습니다. 타임라인과 대사는 현재 적용값을 표시합니다."
      : "입력 범위를 확인하세요. 타임라인과 대사는 현재 적용값을 표시합니다.", "draft");
  } else {
    setStatus(ui.gateStatus, "타임라인에서 적용된 활성·음소거 구간을 확인하세요.", "success");
  }
}

function changesGate(key, value) {
  if (!state.gateDraft || state.gateBusy || state.linkLoading) return;
  state.gateDraft[key] = value;
  state.gateError = "";
  renderGateControls();
  renderTranscript();
}

function buildGateControls() {
  const modeLabel = document.createElement("label");
  modeLabel.className = "field gate-param";
  const modeTitle = document.createElement("span");
  modeTitle.textContent = "RMS 적용 시점";
  const modeSelect = document.createElement("select");
  modeSelect.id = "gate-rmsGateMode";
  modeSelect.append(...Object.entries(gateModes).map(([key, label]) => new Option(label, key)));
  modeSelect.addEventListener("change", () => changesGate("rmsGateMode", modeSelect.value));
  modeLabel.append(modeTitle, modeSelect);
  ui.gateBasic.append(modeLabel);
  gateInputs.set("rmsGateMode", { value: modeSelect });

  for (const [index, field] of gateParams.entries()) {
    const { key, label, min, max, step, unit } = field;
    const wrapper = document.createElement("div");
    wrapper.className = "gate-param";
    const header = document.createElement("div");
    header.className = "gate-param-header";
    const title = document.createElement("label");
    title.htmlFor = `gate-${key}`;
    title.textContent = label;
    const exact = document.createElement("span");
    exact.className = "gate-param-value";
    const number = document.createElement("input");
    const slider = document.createElement("input");
    number.id = `gate-${key}`;
    slider.id = `gate-slider-${key}`;
    slider.setAttribute("aria-label", `${label} 슬라이더`);
    number.type = "number";
    number.step = "any";
    number.required = true;
    slider.type = "range";
    slider.step = String(step);
    for (const input of [number, slider]) {
      input.min = String(min);
      input.max = String(max);
    }
    number.addEventListener("input", () => {
      if (number.validity.valid) slider.value = number.value;
      changesGate(key, number.valueAsNumber);
    });
    slider.addEventListener("input", () => {
      number.value = slider.value;
      changesGate(key, slider.valueAsNumber);
    });
    exact.append(number, unit);
    header.append(title, exact);
    wrapper.append(header, slider);
    (index < 3 ? ui.gateBasic : ui.gateAdvanced).append(wrapper);
    gateInputs.set(key, { value: number, slider });
  }
}

function setGateDraft(settings) {
  state.gateDraft = { ...settings };
  for (const [key, { value, slider }] of gateInputs) {
    value.value = String(settings[key]);
    if (slider) slider.value = value.value;
  }
  state.gateError = "";
  renderGateControls();
  renderTranscript();
}

function renderAppliedSettings() {
  const applied = state.gateApplied;
  ui.gateAppliedSummary.textContent = `현재 적용값 · RMS ${gateModes[applied.rmsGateMode]} · 임계값 ${applied.activityThreshold} · 최소 RMS ${applied.rmsGateDbfs} dBFS`;
  const entries = [["RMS 적용 시점", gateModes[applied.rmsGateMode]],
    ...gateParams.map(({ key, label, unit }) => [label, [applied[key], unit].filter((item) => item !== "").join(" ")])];
  ui.gateAppliedValues.replaceChildren(...entries.map(([label, value]) => {
    const term = document.createElement("dt");
    term.textContent = label;
    const detail = document.createElement("dd");
    detail.textContent = value;
    const row = document.createElement("div");
    row.append(term, detail);
    return row;
  }));
}

async function applyGate() {
  const id = state.reviewId;
  if (state.sharedReviewId || !state.session || state.gateBusy || state.linkLoading || !gateDirty() || !gateValid()
    || !reviewMatchesUrl()) return;
  const request = ++state.reviewRequest;
  state.gateBusy = true;
  state.gateError = "";
  renderGateControls();
  renderTranscript();
  try {
    const result = await api("gate", { id, settings: state.gateDraft });
    if (request !== state.reviewRequest) return;
    if (!result.id) throw new Error("계산된 게이트를 열 수 없습니다.");
    const session = await loadReview(result.id, request, { gateUpdate: true });
    if (request === state.reviewRequest && session) updateUrl(result.id);
  } catch (error) {
    if (request === state.reviewRequest) state.gateError = error.message;
  } finally {
    if (request === state.reviewRequest) {
      state.gateBusy = false;
      renderGateControls();
      renderTranscript();
    }
  }
}

function createTrack(data, index) {
  const row = document.createElement("div");
  row.className = "track-row";
  row.style.setProperty("--track-color", trackColors[index % trackColors.length]);
  const label = document.createElement("div");
  label.className = "track-label";
  const name = document.createElement("strong");
  name.className = "track-person";
  name.textContent = data.name;
  name.title = data.name;
  const status = document.createElement("span");
  status.className = "track-state";
  const listen = document.createElement("button");
  listen.className = "track-listen";
  listen.type = "button";
  listen.textContent = "듣기";
  listen.setAttribute("aria-pressed", "true");
  listen.setAttribute("aria-label", `${data.name} 트랙 듣기`);
  label.append(name, status, listen);

  const surface = document.createElement("div");
  surface.className = "wave-surface";
  const canvas = document.createElement("canvas");
  canvas.className = "waveform";
  canvas.setAttribute("aria-label", `${data.name} 파형`);
  const marker = document.createElement("span");
  marker.className = "track-playhead";
  marker.setAttribute("aria-hidden", "true");
  surface.append(canvas, marker);
  row.append(label, surface);

  const track = {
    ...data,
    color: trackColors[index % trackColors.length],
    row, status, canvas, marker,
    listen: true,
    displayState: "",
  };
  setTrackIntervals(track, data.enabledIntervals);

  listen.addEventListener("click", () => {
    track.listen = !track.listen;
    listen.setAttribute("aria-pressed", String(track.listen));
    row.classList.toggle("is-silent", !track.listen);
    state.playback?.setListening(index, track.listen);
    updatePlayhead();
  });
  let dragging = false;
  const scrubFromPointer = (event) => {
    const bounds = canvas.getBoundingClientRect();
    const fraction = clamp((event.clientX - bounds.left) / Math.max(1, bounds.width), 0, 1);
    seek(state.viewStart + fraction * viewDuration());
  };
  canvas.addEventListener("pointerdown", (event) => {
    if (event.button !== 0) return;
    dragging = true;
    canvas.setPointerCapture(event.pointerId);
    scrubFromPointer(event);
  });
  canvas.addEventListener("pointermove", (event) => {
    if (dragging) scrubFromPointer(event);
  });
  canvas.addEventListener("lostpointercapture", () => { dragging = false; });
  return track;
}

function setTrackIntervals(track, enabled, compare = false) {
  const previous = track.intervalStats;
  const duration = state.session.duration;
  const intervals = [];
  const active = [];
  let cursor = 0;
  let activeSeconds = 0;
  for (const range of enabled || []) {
    const start = clamp(range.start, cursor, duration);
    const end = clamp(range.end, start, duration);
    if (end <= start) continue;
    if (start > cursor) intervals.push({ start: cursor, end: start, kind: "muted" });
    const interval = { start, end, kind: "enabled" };
    intervals.push(interval);
    active.push(interval);
    activeSeconds += end - start;
    cursor = end;
  }
  if (cursor < duration) intervals.push({ start: cursor, end: duration, kind: "muted" });
  track.enabledIntervals = active;
  track.intervals = intervals;
  track.intervalStats = {
    activeCount: active.length,
    mutedCount: intervals.length - active.length,
    activeSeconds,
    mutedSeconds: duration - activeSeconds,
  };
  track.activeDelta = compare ? Math.round((activeSeconds - previous.activeSeconds) * 1000) / 1000 : null;
}

function renderIntervalControls() {
  const previousTrack = ui.intervalTrack.value;
  ui.intervalTrack.replaceChildren(...state.tracks.map(({ id, name }) => new Option(name, id)));
  if (state.tracks.some(({ id }) => id === previousTrack)) ui.intervalTrack.value = previousTrack;
  ui.intervalSummary.replaceChildren(...state.tracks.map((track) => {
    const stats = track.intervalStats;
    const button = document.createElement("button");
    button.type = "button";
    button.className = "interval-track-summary";
    button.dataset.intervalTrack = track.id;
    button.style.setProperty("--track-color", track.color);
    const name = document.createElement("strong");
    name.textContent = track.name;
    const active = document.createElement("span");
    active.textContent = `활성 ${countFormat.format(stats.activeCount)}개 · ${fieldTime(stats.activeSeconds)}`;
    const muted = document.createElement("span");
    muted.textContent = `음소거 ${countFormat.format(stats.mutedCount)}개 · ${fieldTime(stats.mutedSeconds)}`;
    button.append(name, active, muted);
    if (track.activeDelta) {
      const delta = document.createElement("span");
      const sign = track.activeDelta > 0 ? "+" : "−";
      delta.textContent = `이전 적용값 대비 활성 ${sign}${fieldTime(Math.abs(track.activeDelta))}`;
      button.append(delta);
    }
    button.addEventListener("click", () => {
      ui.intervalTrack.value = track.id;
      state.intervalPage = 0;
      ui.intervalDetails.open = true;
      renderIntervals();
    });
    return button;
  }));
  renderIntervals();
}

function updateIntervalSelection() {
  const selection = state.selectedInterval;
  for (const item of ui.intervalList.querySelectorAll("button")) {
    if (selection?.trackId === ui.intervalTrack.value && selection.start === Number(item.dataset.start)) {
      item.setAttribute("aria-current", "true");
    } else {
      item.removeAttribute("aria-current");
    }
  }
}

function renderIntervals() {
  const track = state.tracks.find((item) => item.id === ui.intervalTrack.value);
  const kind = ui.intervalKind.value;
  for (const entry of ui.intervalSummary.children) {
    entry.setAttribute("aria-pressed", String(entry.dataset.intervalTrack === track?.id));
  }
  const intervals = (track?.intervals || []).filter((item) => kind === "all" || item.kind === kind);
  const last = Math.max(0, Math.ceil(intervals.length / intervalPageSize) - 1);
  state.intervalPage = clamp(state.intervalPage, 0, last);
  const start = state.intervalPage * intervalPageSize;
  const page = intervals.slice(start, start + intervalPageSize);
  ui.intervalPages.hidden = last === 0;
  ui.intervalPrevious.disabled = state.intervalPage === 0;
  ui.intervalNext.disabled = state.intervalPage === last;
  ui.intervalPageRange.textContent = `${start + 1}–${start + page.length} / ${countFormat.format(intervals.length)}`;
  ui.intervalEmpty.hidden = intervals.length > 0;
  ui.intervalList.start = start + 1;
  ui.intervalList.replaceChildren(...page.map((interval) => {
    const row = document.createElement("li");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "interval-jump";
    button.dataset.kind = interval.kind;
    button.dataset.start = interval.start;
    const category = document.createElement("strong");
    category.textContent = interval.kind === "enabled" ? "활성" : "음소거";
    const range = document.createElement("span");
    range.textContent = `${timecode(sourceTime(interval.start), true)} – ${timecode(sourceTime(interval.end), true)}`;
    const duration = document.createElement("span");
    duration.textContent = fieldTime(interval.end - interval.start);
    button.append(category, range, duration);
    button.addEventListener("click", () => {
      state.selectedCue = null;
      state.selectedInterval = { ...interval, trackId: track.id };
      seek(interval.start, { keepSelection: true });
      drawTimeline();
      updateIntervalSelection();
    });
    row.append(button);
    return row;
  }));
  ui.intervalList.scrollTop = 0;
  updateIntervalSelection();
}

function viewDuration() {
  return state.session.duration / state.zoom;
}

function setViewStart(start) {
  state.viewStart = clamp(start, 0, Math.max(0, state.session.duration - viewDuration()));
}

function followTime() {
  if (!state.followPlayhead) return;
  const span = viewDuration();
  if (state.time < state.viewStart || state.time > state.viewStart + span) {
    setViewStart(state.time - span * 0.24);
    drawTimeline();
  }
}

function zoomBy(factor) {
  if (!state.session) return;
  const oldSpan = viewDuration();
  const isVisible = state.time >= state.viewStart && state.time <= state.viewStart + oldSpan;
  const anchor = isVisible ? state.time : state.viewStart + oldSpan / 2;
  const fraction = (anchor - state.viewStart) / oldSpan;
  state.zoom = clamp(state.zoom * factor, 1, maximumZoom());
  setViewStart(anchor - viewDuration() * fraction);
  drawTimeline();
  updatePlayhead();
}

function maximumZoom() {
  return overlapDemo.preview ? Math.max(64, overlapDemo.preview.zoom * 2) : 64;
}

function shiftView(direction) {
  state.followPlayhead = false;
  setViewStart(state.viewStart + direction * viewDuration() * 0.8);
  drawTimeline();
  updatePlayhead();
  const outside = state.time < state.viewStart || state.time > state.viewStart + viewDuration();
  state.followTranscript = !outside;
  syncTranscript(true, outside ? state.viewStart : state.time);
}

function visibleTicks(width) {
  return Math.max(2, Math.min(7, Math.floor(width / 100) + 1));
}

function drawTimeline() {
  if (!state.session) return;
  const span = viewDuration();
  const end = state.viewStart + span;
  const width = ui.ruler.clientWidth;
  const divisions = visibleTicks(width);
  ui.ruler.replaceChildren(...Array.from({ length: divisions }, (_, index) => {
    const mark = document.createElement("span");
    mark.className = "ruler-time";
    const fraction = index / (divisions - 1);
    mark.style.left = `${fraction * 100}%`;
    mark.textContent = timecode(sourceTime(state.viewStart + fraction * span));
    return mark;
  }));
  ui.zoomLevel.textContent = `${state.zoom}×`;
  ui.viewRange.textContent = `${timecode(sourceTime(state.viewStart))} – ${timecode(sourceTime(end))}`;
  ui.zoomOut.disabled = state.zoom <= 1;
  ui.zoomIn.disabled = state.zoom >= maximumZoom();
  ui.previousView.disabled = state.viewStart <= 0.001;
  ui.nextView.disabled = end >= state.session.duration - 0.001;
  for (const track of state.tracks) drawWaveform(track, span, divisions);
}

function drawWaveform(track, span, divisions) {
  const { canvas, waveform } = track;
  const width = canvas.clientWidth;
  const height = canvas.clientHeight;
  if (!width || !height) return;
  const ratio = Math.min(devicePixelRatio || 1, 2);
  canvas.width = Math.round(width * ratio);
  canvas.height = Math.round(height * ratio);
  const ctx = canvas.getContext("2d");
  ctx.scale(ratio, ratio);

  const start = state.viewStart;
  const end = start + span;
  const xAt = (seconds) => (seconds - start) / span * width;
  ctx.fillStyle = "#10161d";
  ctx.fillRect(0, 0, width, height);
  ctx.fillStyle = "#343f4c";
  ctx.fillRect(0, height - 5, width, 5);
  for (const interval of audibleIntervals(track)) {
    if (interval.end < start) continue;
    if (interval.start > end) break;
    const x1 = Math.max(0, xAt(interval.start));
    const x2 = Math.min(width, xAt(interval.end));
    ctx.fillStyle = "#244238";
    ctx.fillRect(x1, 0, x2 - x1, height - 5);
    ctx.fillStyle = "#79c9b5";
    ctx.fillRect(x1, height - 5, x2 - x1, 5);
  }
  const selection = state.selectedCue || state.selectedInterval;
  if (selection?.trackId === track.id && selection.end >= start && selection.start <= end) {
    const x1 = Math.max(0, xAt(selection.start));
    const x2 = Math.min(width, xAt(selection.end));
    ctx.fillStyle = "#eec47955";
    ctx.fillRect(x1, 0, Math.max(2, x2 - x1), height);
  }
  const preview = overlapDemo.preview;
  if (preview) {
    const from = preview.item.focusStart ?? preview.item.start;
    const to = preview.item.focusEnd ?? preview.item.end;
    const left = Math.max(0, xAt(from));
    const right = Math.min(width, xAt(to));
    if (right > left) {
      ctx.fillStyle = preview.ranges.has(track.id) ? "#ffb3a143" : "#eec47925";
      ctx.fillRect(left, 0, right - left, height - 5);
    }
  }
  ctx.strokeStyle = "#a1b5c12b";
  ctx.lineWidth = 1;
  ctx.beginPath();
  for (let tick = 1; tick < divisions - 1; tick++) {
    const x = tick * width / (divisions - 1);
    ctx.moveTo(x, 0);
    ctx.lineTo(x, height);
  }
  const mid = (height - 5) / 2;
  ctx.moveTo(0, mid);
  ctx.lineTo(width, mid);
  ctx.stroke();

  const mins = waveform?.mins || [];
  const maxs = waveform?.maxs || [];
  const count = Math.min(mins.length, maxs.length);
  if (!count) return;
  const pointDuration = (track.duration || state.session.duration) / count;
  ctx.strokeStyle = track.color;
  ctx.beginPath();
  for (let x = 0; x < width; x++) {
    const first = Math.floor((start + x / width * span) / pointDuration);
    if (first >= count) break;
    const last = Math.min(count, Math.max(first + 1, Math.ceil((start + (x + 1) / width * span) / pointDuration)));
    let minimum = 0;
    let maximum = 0;
    for (let point = first; point < last; point++) {
      minimum = Math.min(minimum, mins[point] || 0);
      maximum = Math.max(maximum, maxs[point] || 0);
    }
    ctx.moveTo(x + 0.5, mid - clamp(maximum * 1.65, 0, 1) * (mid - 5));
    ctx.lineTo(x + 0.5, mid + clamp(-minimum * 1.65, 0, 1) * (mid - 5) + 0.6);
  }
  ctx.stroke();
}

function demoElement(tag, className, content = "") {
  const element = document.createElement(tag);
  element.className = className;
  element.textContent = content;
  return element;
}

function resetOverlapDemo() {
  clearTimeout(overlapDemo.timer);
  overlapDemo.request++;
  overlapDemo.id = null;
  overlapDemo.packet = null;
  overlapDemo.caseKey = "";
  overlapDemo.scope = "all";
  closeOverlapPreview();
  ui.overlapDemo.hidden = true;
  ui.overlapDemoCases.replaceChildren();
}

function configureOverlapDemo(session) {
  if (overlapDemo.id === session.id) return;
  resetOverlapDemo();
  if (session.overlapDemo !== true) return;
  overlapDemo.id = session.id;
  ui.overlapDemo.hidden = false;
  ui.overlapDemoLive.hidden = Boolean(state.sharedReviewId) || session.overlapDemoLive !== true;
  ui.overlapDemoLiveNote.hidden = ui.overlapDemoLive.hidden;
  renderOverlapDemo({ status: "loading" });
  updateOverlapDemo();
}

function canRetryOverlapCase(item) {
  return item.status === "error" || Boolean(item.refreshError)
    || (item.status === "missing" && ["capacity", "quota"].includes(item.missingReason));
}

async function updateOverlapDemo(listen, { retryFailed = false, caseId, missingOnly = false } = {}) {
  const id = overlapDemo.id;
  const previous = overlapDemo.packet;
  if (!id || (listen === "live" && (ui.overlapDemoLive.hidden || previous?.provenance?.requestedModel !== reviewListeningModel))) return;
  if (retryFailed && !previous?.cases?.some(canRetryOverlapCase)) return;
  clearTimeout(overlapDemo.timer);
  const request = ++overlapDemo.request;
  if (listen) {
    if (missingOnly) {
      closeOverlapPreview();
      renderOverlapDemo({ ...previous, status: "running" });
    } else if (!retryFailed) {
      closeOverlapPreview();
      overlapDemo.caseKey = "";
      ui.overlapDemoCases.replaceChildren();
    } else {
      const cases = previous.cases.map((item) => item.status === "error"
        ? { ...item, status: "pending", phase: null, reason: "" } : item);
      renderOverlapDemo({ ...previous, status: "running", cases });
    }
    ui.overlapDemoRun.disabled = true;
    ui.overlapDemoLive.disabled = true;
    ui.overlapDemoLiveMissing.disabled = true;
    setStatus(ui.overlapDemoStatus, missingOnly ? "추가 구간의 오디오와 RMS로 새 판정을 요청하는 중입니다."
      : retryFailed ? "실패한 구간의 새 청취를 요청하는 중입니다."
      : caseId ? "선택한 구간의 새 청취를 요청하는 중입니다."
      : listen === "live" ? "새 청취를 요청하는 중입니다." : "저장된 Hydrogen 판정을 불러오는 중입니다.");
  }
  try {
    const body = { id, ...(listen === "live" ? { listen } : {}),
      ...(retryFailed ? { retryFailed } : {}), ...(caseId ? { caseId } : {}), ...(missingOnly ? { missingOnly } : {}) };
    const packet = await (listen ? api("overlap-demo", body)
      : api("overlap-demo?id=" + encodeURIComponent(id)));
    if (request !== overlapDemo.request) return;
    renderOverlapDemo(packet);
    if (overlapDemo.packet.status === "running") overlapDemo.timer = setTimeout(updateOverlapDemo, packet.provenance?.listening === "live" ? 250 : 450);
  } catch (error) {
    if (request !== overlapDemo.request) return;
    renderOverlapDemo({ ...previous, status: "error", error: error.message });
  }
}

function renderOverlapScope() {
  for (const button of ui.overlapDemoFilters.children) {
    button.setAttribute("aria-pressed", String(button.dataset.caseScope === overlapDemo.scope));
  }
  for (const row of ui.overlapDemoCases.children) {
    row.hidden = overlapDemo.scope !== "all" && row.dataset.caseScope !== overlapDemo.scope;
  }
}

function renderOverlapDemo(packet) {
  if (packet.cases?.length && (packet.provenance?.requestedModel !== reviewListeningModel
      || packet.cases.some((item) => (item.status === "ready" || item.listeningModel)
        && item.listeningModel !== reviewListeningModel))) {
    packet = { status: "error", error: "이 응답의 Hydrogen 모델을 확인할 수 없습니다. 저장된 판정을 다시 불러오세요." };
  }
  overlapDemo.packet = packet;
  const { status, cases = [], provenance, error } = packet;
  const selected = overlapDemo.preview?.item;
  if (selected && !cases.some((item) => item.id === selected.id && item.status === "ready")) closeOverlapPreview();
  const busy = status === "running" || status === "loading";
  const canListenToOne = !ui.overlapDemoLive.hidden && !busy && status !== "unavailable";
  const supplemental = cases.filter((item) => item.supplemental === true);
  const supplementalCount = packet.supplementalCount ?? supplemental.length;
  const remainingSupplemental = supplemental.filter((item) => item.status !== "ready" || item.rmsInPrompt !== true).length;
  const baselineCount = cases.length - supplemental.length;
  ui.overlapDemoRun.disabled = busy || status === "unavailable";
  ui.overlapDemoLive.disabled = ui.overlapDemoRun.disabled || provenance?.requestedModel !== reviewListeningModel;
  ui.overlapDemoLiveMissing.hidden = ui.overlapDemoLive.hidden || !supplementalCount || status === "unavailable";
  ui.overlapDemoLiveMissing.disabled = busy || !remainingSupplemental;
  ui.overlapDemoLiveMissing.textContent = remainingSupplemental ? `추가 ${remainingSupplemental}개 RMS 포함 새 청취` : "추가 구간 RMS 청취 완료";
  ui.overlapDemoLive.textContent = supplementalCount ? `기존 ${baselineCount}개 새 청취` : "Gemini로 새 청취";
  ui.overlapDemoRetry.hidden = ui.overlapDemoLive.hidden || status !== "error"
    || provenance?.listening !== "live" || !cases.some(canRetryOverlapCase);
  const scopeLabel = cases.length ? ` (${cases.length}개 구간)` : "";
  ui.overlapDemoRun.textContent = `저장된 판정 불러오기${scopeLabel}`;
  const source = provenance?.listening === "live" ? "Hydrogen 청취 판정"
    : ["historical", "saved_contribution"].includes(provenance?.listening) ? "저장된 Hydrogen 판정" : "";
  const completed = packet.completedCount ?? cases.filter((item) => item.status === "ready").length;
  const total = packet.selectedCount ?? cases.filter((item) => item.status !== "skipped").length;
  const live = packet.liveCount ?? cases.filter((item) => item.status === "ready" && item.listeningSource === "live").length;
  const archival = cases.filter((item) => item.status === "ready" && item.listeningSource === "historical").length;
  const saved = Number.isFinite(packet.savedCount) ? packet.savedCount + archival : Math.max(0, completed - live);
  const missing = packet.missingCount ?? cases.filter((item) => item.status === "missing").length;
  const failures = cases.filter((item) => item.status === "error").length;
  const retained = cases.filter((item) => item.status === "ready" && item.refreshError).length;
  const pending = cases.filter((item) => item.status === "pending").length;
  ui.overlapDemoOverview.hidden = !cases.length;
  ui.overlapDemoFilters.hidden = !supplementalCount;
  ui.overlapDemoCounts.textContent = [
    `전체 ${cases.length}개`, `판정 완료 ${completed}개`, `새 청취 ${live}개`,
    `저장된 청취 ${saved}개`, `청취 미확보 ${missing}개`, pending ? `대기 ${pending}개` : "", failures ? `오류 ${failures}개` : "",
    retained ? `이전 판정 유지 ${retained}개` : "",
  ].filter(Boolean).join(" · ");
  for (const button of ui.overlapDemoFilters.children) {
    const label = { all: `전체 ${cases.length}`, baseline: `기존 ${baselineCount}`, supplemental: `추가 ${supplementalCount}` }[button.dataset.caseScope];
    if (button.textContent !== label) button.textContent = label;
  }
  const message = {
    loading: "검토할 구간을 불러오는 중입니다.",
    idle: "저장된 Hydrogen 판정을 불러와 트랙별 유지·음소거 결과를 확인하세요.",
    running: `검토 중 ${packet.settledCount ?? completed}/${total}개 확인`,
    ready: `${completed}개 구간 검토 완료${missing ? ` · 청취 미확보 ${missing}개` : ""}`,
    error: error || "구간 분석에 실패했습니다. 다시 시도하세요.",
    unavailable: "이 리뷰에서는 누음 분석을 실행할 수 없습니다.",
  }[status];
  setStatus(ui.overlapDemoStatus, source && ["running", "ready"].includes(status) ? `${message} · ${source}` : message,
    status === "error" ? "error" : status === "ready" ? "success" : "");
  const caseKey = JSON.stringify([cases, provenance?.listening, packet.missingOnly, canListenToOne]);
  if (caseKey === overlapDemo.caseKey) return;
  overlapDemo.caseKey = caseKey;
  ui.overlapDemoCases.replaceChildren(...cases.map((item) => renderOverlapCase(item,
    packet.missingOnly && !item.supplemental ? "historical" : provenance?.listening, canListenToOne)));
  renderOverlapScope();
  renderOverlapPreview();
}

function overlapListeningLabel(source) {
  return {
    live: "Gemini 새 청취",
    historical: "기존 Gemini 청취 기록",
    saved_contribution: "저장된 Gemini 청취",
  }[source] || "청취 기록";
}

function overlapDecisionLabel(track) {
  if (track.contribution === "uncertain") return "자체 발화 불확실";
  return {
    spill_only: "누음만 들림",
    no_voice: "자체 발화 없음",
    own_voice: "직접 발화",
    mixed: "직접 발화와 누음",
    voice_and_spill: "직접 발화와 누음",
    unclear: "판단 보류",
  }[track.classification] || "";
}

function renderOverlapCase(item, listening, canListenToOne) {
  const row = demoElement("li", "overlap-demo-case");
  row.dataset.caseId = item.id;
  row.dataset.status = item.status;
  row.dataset.caseScope = item.supplemental === true ? "supplemental" : "baseline";
  if (item.phase) row.dataset.phase = item.phase;
  const listeningSource = item.listeningSource || listening;
  const listeningLabel = overlapListeningLabel(listeningSource);
  const caption = { pending: "대기", running: "검토 중", ready: "검토 완료", error: "오류", skipped: "이번 실행 제외", missing: "Hydrogen 청취 결과 미확보" }[item.status];
  const phase = { loading: "오디오 준비 중", listening: listeningSource === "live" ? "Gemini 청취 중" : "저장된 청취 결과 확인 중", applying: "Gemini 판정 반영 중" }[item.phase];
  const heading = demoElement("div", "overlap-demo-case-heading");
  heading.append(demoElement("h3", "", item.title), demoElement("span", "overlap-demo-case-status", phase || caption));
  row.append(heading);
  const steps = [["loading", "오디오 준비"], ["listening", listeningLabel],
    ["applying", "판정 반영"], ["ready", "완료"]];
  const currentStep = steps.findIndex(([key]) => key === (item.phase || item.status));
  const trail = demoElement("ol", "overlap-demo-steps");
  trail.setAttribute("aria-label", "분석 단계");
  steps.forEach(([_, label], index) => {
    const step = demoElement("li", "", label);
    if (item.status === "ready" || index < currentStep) step.dataset.complete = "true";
    else if (index === currentStep) step.setAttribute("aria-current", "step");
    trail.append(step);
  });
  if (item.status !== "missing") row.append(trail);
  if (typeof item.listeningModel === "string" && item.listeningModel) {
    let inputs = "";
    if (item.status === "ready") inputs = item.rmsInPrompt === true ? " · 오디오 + 구간 RMS 입력" : " · 오디오만 입력";
    row.append(demoElement("p", "overlap-demo-model", `청취 모델 · ${item.listeningModel}${inputs}`));
  }
  const { start, end, focusStart, focusEnd } = item;
  const validContext = [start, end].every(Number.isFinite) && start >= 0 && start < end && end <= state.session.duration;
  if (validContext) {
    const from = Number.isFinite(focusStart) ? focusStart : start;
    const to = Number.isFinite(focusEnd) ? focusEnd : end;
    row.append(demoElement("p", "overlap-demo-case-time", `${timecode(sourceTime(from), true)} – ${timecode(sourceTime(to), true)}`));
  }
  if (item.reason) row.append(demoElement("p", "overlap-demo-reason", item.reason));
  if (item.refreshError) row.append(demoElement("p", "overlap-demo-reason", `저장된 판정 표시 중 · 새 청취 미완료 · ${item.refreshError}`));
  if (item.status === "ready" && item.tracks?.length) {
    const nameFor = (id) => id && item.tracks.find((track) => track.trackId === id)?.name;
    const main = nameFor(item.mainTrackId);
    row.append(demoElement("p", "overlap-demo-case-status", `Gemini 대표 마이크 · ${main || "판단 보류"}`));
    if (item.mainReason) row.append(demoElement("p", "overlap-demo-reason", `대표 판단 근거 · ${item.mainReason}`));
    if (item.orderCheck) {
      const { firstMain, reversedMain, sameActions } = item.orderCheck;
      const consistency = sameActions ? "트랙별 유지·음소거 동일" : "트랙별 유지·음소거 다름";
      row.append(demoElement("p", "overlap-demo-order-check",
        `마이크 순서 재검사 · 최초 ${firstMain || "판단 보류"} · 역순 ${reversedMain || "판단 보류"} · ${consistency}`));
    }
    const decisions = demoElement("ul", "overlap-demo-tracks");
    const trackReason = demoElement("ul", "overlap-demo-tracks");
    for (const track of item.tracks) {
      const entry = demoElement("li", "");
      entry.dataset.action = track.action;
      const action = track.action === "disable" ? "음소거" : "유지";
      const classification = overlapDecisionLabel(track);
      entry.append(demoElement("strong", "", track.name), ` · ${action}${classification ? ` (${classification})` : ""}`);
      decisions.append(entry);
      const rms = Number.isFinite(track.rmsDbfs) ? `${item.rmsInPrompt === true ? "판정 구간" : "참고"} RMS ${measurementFormat.format(track.rmsDbfs)} dBFS` : "";
      if (track.why || rms) trackReason.append(demoElement("li", "", [track.name, track.why, rms].filter(Boolean).join(" · ")));
    }
    row.append(decisions);
    if (trackReason.children.length) {
      const details = demoElement("details", "overlap-demo-details");
      details.append(demoElement("summary", "", "Gemini 트랙별 판단 근거"), trackReason);
      row.append(details);
    }
  }
  if (!validContext) return row;
  const actions = demoElement("div", "overlap-demo-controls");
  if (item.status === "ready") {
    for (const [mode, caption] of [["locate", "타임라인"], ["a", "A 기존 게이트"], ["b", "B Hydrogen 판정"]]) {
      const button = demoElement("button", `button demo-${mode}`, caption);
      button.type = "button";
      button.setAttribute("aria-label", `${item.title} ${caption}`);
      button.setAttribute("aria-controls", "timeline-workspace");
      button.setAttribute("aria-pressed", "false");
      button.disabled = mode !== "locate" && !state.playback;
      button.addEventListener("click", () => previewOverlapCase(item, mode));
      actions.append(button);
    }
  }
  if (canListenToOne) {
    const button = demoElement("button", "button compact demo-case-live", "이 구간만 새 청취");
    button.type = "button";
    button.setAttribute("aria-label", `${item.title}만 Gemini로 새 청취`);
    button.setAttribute("aria-describedby", "overlap-demo-live-note");
    button.addEventListener("click", () => updateOverlapDemo("live", { caseId: item.id }));
    actions.append(button);
  }
  if (actions.children.length) row.append(actions);
  return row;
}

function previewIntervals(item) {
  const ranges = new Map();
  const patches = new Map();
  for (const patch of item.patches || []) {
    const { trackId, start, end, edgeFadeMs } = patch;
    const track = state.tracks.find((entry) => entry.id === trackId);
    if (!track || patches.has(trackId) || ![start, end].every(Number.isFinite)
      || start < item.start || end > item.end || end <= start) continue;
    const enabled = track.enabledIntervals;
    if (!enabled.some((range) => range.start < end && range.end > start)) continue;
    patches.set(trackId, { start, end, edgeFadeMs: Number.isFinite(edgeFadeMs) ? edgeFadeMs : 0 });
    ranges.set(trackId, enabled.flatMap((range) => {
      if (range.end <= start || range.start >= end) return [range];
      const retained = [];
      if (range.start < start) retained.push({ ...range, end: start });
      if (end < range.end) retained.push({ ...range, start: end });
      return retained;
    }));
  }
  return { ranges, patches };
}

function previewOverlapCase(item, mode) {
  closeOverlapPreview();
  state.playback?.pause();
  const { ranges, patches } = mode === "b" ? previewIntervals(item) : { ranges: new Map(), patches: new Map() };
  const playingSample = mode !== "locate";
  const span = Math.max(12, item.end - item.start + 6);
  const zoom = Math.max(1, 2 ** Math.round(Math.log2(state.session.duration / span)));
  overlapDemo.preview = { item, mode, ranges, patches, zoom, previousGate: ui.gate.checked };
  if (playingSample) {
    ui.gate.checked = true;
    ui.gate.disabled = true;
  }
  state.selectedCue = null;
  state.selectedInterval = null;
  updateIntervalSelection();
  state.zoom = zoom;
  setViewStart((item.start + item.end - viewDuration()) / 2);
  seek(playingSample ? item.start : (item.focusStart ?? item.start), { keepDemo: true });
  syncPlaybackGate();
  renderOverlapPreview();
  drawTimeline();
  if (playingSample) play(item.end);
  if (matchMedia("(max-width: 780px)").matches || mode === "locate") ui.overlapDemoPreview.scrollIntoView({ block: "nearest" });
}

function renderOverlapPreview() {
  const preview = overlapDemo.preview;
  for (const row of ui.overlapDemoCases.children) {
    const selected = preview?.item.id === row.dataset.caseId;
    row.dataset.selected = String(selected);
    for (const button of row.querySelectorAll("[aria-pressed]")) {
      button.setAttribute("aria-pressed", String(selected && button.classList.contains(`demo-${preview.mode}`)));
    }
  }
  ui.overlapDemoPreview.hidden = !preview;
  if (!preview) return;
  for (const [mode, button] of [["a", ui.overlapDemoPreviewA], ["b", ui.overlapDemoPreviewB]]) {
    button.disabled = !state.playback;
    button.setAttribute("aria-pressed", String(preview.mode === mode));
  }
  const variant = { locate: "검토 구간", a: "A · 기존 게이트", b: "B · Hydrogen 판정" }[preview.mode];
  const unchanged = preview.mode === "b" && !preview.ranges.size ? " · A와 동일" : "";
  ui.overlapDemoPreviewStatus.textContent = `${preview.item.title} · ${variant}${unchanged}`;
}

function closeOverlapPreview() {
  const preview = overlapDemo.preview;
  if (!preview) return;
  overlapDemo.preview = null;
  if (preview.mode !== "locate") {
    state.playback?.pause();
    ui.gate.checked = preview.previousGate;
    ui.gate.disabled = false;
    syncPlaybackGate();
  }
  if (state.zoom > 64) {
    state.zoom = 64;
    setViewStart(state.time - viewDuration() / 2);
  }
  renderOverlapPreview();
  drawTimeline();
  updatePlayhead();
}

function audibleIntervals(track) {
  return overlapDemo.preview?.ranges.get(track.id) || track.enabledIntervals;
}

function isEnabled(track, time) {
  return audibleIntervals(track).some(({ start, end }) => start <= time && time < end);
}

function updatePlayhead(seeked = false) {
  if (!state.session) return;
  ui.clock.textContent = timecode(sourceTime(), true);
  ui.scrub.value = String(state.time);
  ui.scrub.setAttribute("aria-valuetext", "원본 " + timecode(sourceTime(), true));
  const position = (state.time - state.viewStart) / viewDuration();
  for (const track of state.tracks) {
    const active = isEnabled(track, state.time);
    const display = active ? "활성" : "음소거";
    if (display !== track.displayState) {
      track.status.textContent = display;
      track.status.classList.toggle("is-active", active);
      track.displayState = display;
    }
    track.marker.hidden = position < 0 || position > 1;
    track.marker.style.left = `${position * 100}%`;
  }
  syncTranscript(seeked);
}

function showPlaybackStatus(message, kind = "") {
  ui.playbackStatus.hidden = !message;
  setStatus(ui.playbackStatus, message, kind);
}

function setTransportCaption() {
  const running = state.playing || state.starting;
  const caption = running ? "일시정지" : "재생";
  ui.play.setAttribute("aria-label", caption);
  ui.playLabel.textContent = caption;
  ui.playIcon.classList.toggle("paused-icon", running);
}

function syncPlaybackGate() {
  if (!state.playback) return;
  state.playback.setGate(state.tracks.map((track) => track.enabledIntervals), ui.gate.checked);
  state.playback.setPreview(state.tracks.map((track) => overlapDemo.preview?.patches.get(track.id)));
}

function configurePlayback(session) {
  if (!state.playback && session.pcm?.channels === session.tracks.length) {
    try {
      const playback = new ReviewPlayback(session.pcm, (chunk) => (
        "/api/review/pcm?" + new URLSearchParams({ id: state.reviewId, chunk: String(chunk) })
      ), (status, reason) => {
        if (state.playback === playback) playbackChanged(status, reason);
      });
      state.playback = playback;
      state.tracks.forEach((track, index) => playback.setListening(index, track.listen));
    } catch {
      // Older or invalid audio manifests still expose waveform and search.
    }
  }
  ui.play.disabled = !state.playback;
  if (state.playback) syncPlaybackGate();
  else showPlaybackStatus("이 리뷰의 재생용 오디오를 불러올 수 없습니다.", "error");
}

function playbackChanged(status, reason) {
  state.playing = status === "playing";
  state.starting = status === "buffering";
  state.time = Math.min(state.playback.time, state.session.duration);
  setTransportCaption();
  if (status === "buffering") {
    showPlaybackStatus(reason === "network" ? "다음 오디오를 불러오는 중입니다." : "재생 위치를 준비하는 중입니다.");
  } else if (status === "error") {
    const message = reason === "interrupted" ? "오디오 재생이 중단되었습니다. 재생을 다시 누르세요."
      : reason === "network" ? "오디오를 불러오지 못했습니다. 재생을 다시 누르세요."
        : "오디오를 재생하지 못했습니다. 재생을 다시 누르세요.";
    showPlaybackStatus(message, "error");
  } else {
    showPlaybackStatus("");
  }
  if (state.playback.active) {
    if (!state.frame) state.frame = requestAnimationFrame(tick);
  } else {
    cancelAnimationFrame(state.frame);
    state.frame = 0;
  }
  followTime();
  updatePlayhead();
}

function seek(time, { keepSelection = false, followTranscript = true, keepDemo = false } = {}) {
  if (!state.session) return;
  if (!keepDemo) closeOverlapPreview();
  state.time = clamp(time, 0, state.session.duration);
  state.followPlayhead = true;
  if (followTranscript) state.followTranscript = true;
  if (state.playback) {
    state.playback.seek(state.time);
    state.time = Math.min(state.playback.time, state.session.duration);
  }
  const selection = state.selectedCue || state.selectedInterval;
  if (!keepSelection && selection && (state.time < selection.start || state.time >= selection.end)) {
    state.selectedCue = null;
    state.selectedInterval = null;
    updateIntervalSelection();
    drawTimeline();
  }
  followTime();
  updatePlayhead(followTranscript);
}

function tick() {
  state.frame = 0;
  if (!state.playback?.active) return;
  state.time = Math.min(state.playback.time, state.session.duration);
  followTime();
  updatePlayhead();
  state.frame = requestAnimationFrame(tick);
}

function play(end) {
  if (!state.playback || state.playback.active) return;
  if (end === undefined && overlapDemo.preview?.mode !== "locate") closeOverlapPreview();
  state.followPlayhead = true;
  state.followTranscript = true;
  if (state.time >= state.session.duration - 0.015) seek(0);
  state.playback.play(end);
  followTime();
  updatePlayhead(true);
}

function togglePlayback() {
  if (state.playback?.active) {
    state.playback.pause();
    return;
  }
  const preview = overlapDemo.preview;
  if (preview && preview.mode !== "locate") {
    if (state.time >= preview.item.end) previewOverlapCase(preview.item, preview.mode);
    else play(preview.item.end);
    return;
  }
  play();
}

function renderFilters() {
  const options = [{ id: "", name: "전체" }, ...state.tracks];
  ui.filters.replaceChildren(...(state.tracks.length ? options.map((track) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "filter";
    button.textContent = track.name;
    button.dataset.track = track.id;
    button.setAttribute("aria-pressed", String(state.filter === track.id));
    button.addEventListener("click", () => {
      state.filter = track.id;
      for (const option of ui.filters.children) {
        option.setAttribute("aria-pressed", String(option.dataset.track === track.id));
      }
      changeTranscriptSearch();
    });
    return button;
  }) : []));
}

function searchable(value) {
  return value.normalize("NFC").toLocaleLowerCase("ko-KR");
}

function showMatch(element, text, query, spans) {
  if (Array.isArray(spans) && spans.length) {
    let cursor = 0;
    for (const span of spans) {
      if (!Array.isArray(span)) continue;
      const [first, last] = span;
      const end = Math.min(last, text.length);
      if (!Number.isInteger(first) || !Number.isInteger(last) || first < cursor || end <= first) continue;
      element.append(document.createTextNode(text.slice(cursor, first)));
      const mark = document.createElement("mark");
      mark.textContent = text.slice(first, end);
      element.append(mark);
      cursor = end;
    }
    element.append(document.createTextNode(text.slice(cursor)));
    return;
  }
  if (!query) {
    element.textContent = text;
    return;
  }
  const normalized = searchable(text);
  let cursor = 0;
  let match = normalized.indexOf(query);
  while (match !== -1) {
    element.append(document.createTextNode(text.slice(cursor, match)));
    const mark = document.createElement("mark");
    mark.textContent = text.slice(match, match + query.length);
    element.append(mark);
    cursor = match + query.length;
    match = normalized.indexOf(query, cursor);
  }
  element.append(document.createTextNode(text.slice(cursor)));
}

function cueLinkDetails(links, tracks) {
  const details = document.createElement("details");
  details.className = "cue-links";
  const summary = document.createElement("summary");
  summary.textContent = `직접 연결 ${countFormat.format(links.length)}쌍`;
  const list = document.createElement("ul");
  const describe = (cue) => `${tracks.get(cue.trackId)?.name || cue.trackId} ${timecode(sourceTime(cue.start), true)}`;
  list.append(...links.map(({ first, second, evidence }) => {
    const item = document.createElement("li");
    item.dataset.linkFirst = first.sourceIndex;
    item.dataset.linkSecond = second.sourceIndex;
    const overlap = evidence?.overlapSeconds;
    const duration = Number.isFinite(overlap) ? ` · ${measurementFormat.format(overlap)}초 겹침` : "";
    item.textContent = `${describe(first)} ↔ ${describe(second)}${duration}`;
    return item;
  }));
  details.append(summary, list);
  return details;
}

function cueElement(entry, tracks, query) {
  const { cue, kind, primary, indented, rank, rmsDbfs, throughOtherCues, links, match, contextKind } = entry;
  const track = tracks.get(cue.trackId);
  const row = document.createElement("li");
  row.dataset.cueIndex = cue.sourceIndex;
  row.toggleAttribute("data-search-detail", Boolean(cue.parent));
  const button = document.createElement("button");
  button.type = "button";
  button.className = "cue";
  button.style.setProperty("--track-color", track?.color || "");
  const meta = document.createElement("span");
  meta.className = "cue-meta";
  const time = document.createElement("span");
  time.className = "cue-time";
  const start = timecode(sourceTime(cue.start), true);
  const end = timecode(sourceTime(cue.end), true);
  time.textContent = start;
  time.title = `원본 ${start} – ${end}`;
  const speaker = document.createElement("span");
  speaker.className = "cue-speaker";
  speaker.textContent = track?.name || cue.trackId;
  const words = document.createElement("span");
  words.className = "cue-text";
  showMatch(words, match?.text ?? cue.text, query, match?.matchSpans);
  if (match) {
    const range = document.createElement("span");
    range.className = "cue-range";
    range.append(time, ` – ${end}`);
    meta.append(range, speaker);
  } else {
    meta.append(time, speaker);
  }
  if (cue.parent && match?.timing === "single-cue") {
    const timing = document.createElement("span");
    timing.className = "cue-timing";
    timing.textContent = "짧은 대사 전체 범위";
    meta.append(timing);
  }
  if (match) {
    const measured = document.createElement("span");
    measured.className = "cue-measured-rms";
    measured.textContent = "구간 RMS 미측정";
    if (Number.isFinite(match.rmsDbfs)) {
      row.dataset.searchRmsDbfs = match.rmsDbfs;
      measured.textContent = `구간 RMS ${measurementFormat.format(match.rmsDbfs)} dBFS`;
    }
    meta.append(measured);
  }
  if (kind) {
    row.dataset.cueKind = kind;
    row.dataset.cueGroup = primary.sourceIndex;
    row.toggleAttribute("data-indented", indented);
    if (rank) {
      row.dataset.cueRank = rank;
      const order = document.createElement("span");
      order.className = "cue-rank";
      order.textContent = `${rank}위`;
      meta.append(order);
    }
    const relation = document.createElement("span");
    relation.className = "cue-relation";
    relation.textContent = cueRelations[kind];
    if (kind !== "primary") {
      const primaryTrack = tracks.get(primary.trackId)?.name || primary.trackId;
      relation.title = `대표 대사 ${primaryTrack} · ${timecode(sourceTime(primary.start), true)}`;
      if (throughOtherCues) relation.title += " · 다른 대사를 거쳐 연결";
    }
    meta.append(relation);
    if (rank) {
      const rms = document.createElement("span");
      rms.className = "cue-rms";
      rms.textContent = "RMS 미측정";
      rms.title = "직접 겹침 구간 RMS";
      if (Number.isFinite(rmsDbfs)) {
        row.dataset.rmsDbfs = rmsDbfs;
        rms.textContent = `${match ? "겹침 RMS" : "RMS"} ${measurementFormat.format(rmsDbfs)} dBFS`;
      }
      meta.append(rms);
    }
  }
  button.append(meta, words);
  if (cue.parent) {
    const context = document.createElement("span");
    context.className = "cue-context";
    const label = contextKind ? `${cueRelations[contextKind]} · ` : "";
    context.textContent = `${label}${timecode(sourceTime(cue.parent.start), true)} ${cue.parent.text}`;
    button.append(context);
  }
  row.append(button);
  if (links?.length) row.append(cueLinkDetails(links, tracks));
  button.addEventListener("click", () => {
    state.selectedInterval = null;
    state.selectedCue = cue;
    seek(cue.start - transcriptLeadInSeconds, { keepSelection: true });
    drawTimeline();
    updateIntervalSelection();
    if (!state.playing) play();
  });
  return { ...entry, button, row };
}

function transcriptRelationships(segments, groups) {
  const relationships = new Map();
  if (!Array.isArray(groups) || !groups.length) return relationships;
  const byIndex = new Map(segments.map((cue) => [cue.sourceIndex, cue]));
  for (const packet of groups) {
    const primary = byIndex.get(packet?.primary);
    if (!primary || relationships.has(primary) || !Array.isArray(packet.related)) continue;
    const ranked = packet.related.some((item) => item?.kind === "candidate");
    const used = new Set([primary]);
    const related = [];
    for (const [index, item] of packet.related.entries()) {
      const cue = byIndex.get(item?.index);
      if (!cue || used.has(cue) || relationships.has(cue) || item.kind === "primary" || !Object.hasOwn(cueRelations, item.kind)) {
        continue;
      }
      used.add(cue);
      related.push({ cue, kind: item.kind, rank: ranked ? index + 2 : null, rmsDbfs: item.rmsDbfs });
    }
    if (!related.length) continue;
    if (!ranked) {
      related.sort((left, right) => Number(left.kind === "review") - Number(right.kind === "review")
        || left.cue.start - right.cue.start || left.cue.sourceIndex - right.cue.sourceIndex);
    }
    const members = [{ cue: primary, kind: "primary", rank: ranked ? 1 : null, rmsDbfs: packet.rmsDbfs }, ...related];
    const edges = ranked && Array.isArray(packet.links) ? packet.links : [];
    const direct = new Set();
    const links = edges.flatMap((edge) => {
      const first = byIndex.get(edge?.first);
      const second = byIndex.get(edge?.second);
      if (first === second || !used.has(first) || !used.has(second)) return [];
      if (first === primary) direct.add(second);
      if (second === primary) direct.add(first);
      return [{ first, second, evidence: edge.evidence }];
    });
    const group = { primary, members, links, direct, linksKey: JSON.stringify(edges) };
    for (const member of members) relationships.set(member.cue, { kind: member.kind, group });
  }
  return relationships;
}

function transcriptPages(cues, relationships) {
  const included = new Set(cues);
  const locations = new Map();
  const pages = [{ first: 0, entries: [] }];
  let first = 0;
  for (const cue of cues) {
    if (locations.has(cue.key)) continue;
    const group = relationships?.get(cue)?.group;
    const entries = group ? group.members.filter((member) => included.has(member.cue)).map((member) => ({
      ...member, primary: group.primary,
      indented: member.kind !== "primary" && included.has(group.primary),
      throughOtherCues: member.kind === "candidate" && group.links.length > 0 && !group.direct.has(member.cue),
      links: member.kind === "primary" ? group.links : null,
      linksKey: member.kind === "primary" ? group.linksKey : null,
    })) : [{ cue }];
    let page = pages.at(-1);
    if (page.entries.length && page.entries.length + entries.length > transcriptPageSize) {
      page = { first, entries: [] };
      pages.push(page);
    }
    for (const entry of entries) {
      locations.set(entry.cue.key, { page: pages.length - 1, row: page.entries.length });
      page.entries.push(entry);
      first++;
    }
  }
  return { pages, locations };
}

function transcriptCriteria() {
  const mode = ui.searchMode.value;
  const query = ui.query.value.trim().normalize("NFC");
  const minRms = ui.searchRms.value === "" ? null : ui.searchRms.valueAsNumber;
  const { badInput, rangeUnderflow, rangeOverflow } = ui.searchRms.validity;
  const invalidRms = badInput || rangeUnderflow || rangeOverflow || (minRms !== null && !Number.isFinite(minRms));
  const capability = state.transcript.search;
  const hasInput = Boolean(query) || minRms !== null;
  const blocked = invalidRms || (minRms !== null && capability?.rms !== "ready")
    || (mode === "detail" && capability?.detail !== "ready");
  const remote = hasInput && !blocked && capability?.[mode] === "ready";
  const key = JSON.stringify([state.reviewId, capability?.revision, mode, query, state.filter, minRms, blocked, remote]);
  return { mode, query, minRms, invalidRms, capability, hasInput, blocked, remote, key };
}

function requestTranscriptSearch(wait = 0) {
  const criteria = transcriptCriteria();
  const page = criteria.mode === "detail" ? state.transcriptPage : 0;
  const key = JSON.stringify([criteria.key, page]);
  const old = state.transcriptSearch;
  if (old.key === key) {
    renderTranscript();
    return;
  }
  clearTimeout(state.transcriptSearchTimer);
  const request = ++state.transcriptSearchRequest;
  const id = state.reviewId;
  state.transcriptSearch = { key, criteriaKey: criteria.key, pending: criteria.remote, total: old.criteriaKey === criteria.key ? old.total : 0 };
  renderTranscript(false);
  if (!id || !criteria.remote) return;

  const current = () => request === state.transcriptSearchRequest && id === state.reviewId;
  const query = new URLSearchParams({ id, mode: criteria.mode, q: criteria.query });
  if (state.filter) query.set("track", state.filter);
  if (criteria.minRms !== null) query.set("minRms", String(criteria.minRms));
  if (criteria.mode === "detail") {
    query.set("offset", String(page * transcriptPageSize));
    query.set("limit", String(transcriptPageSize));
  }
  state.transcriptSearchTimer = setTimeout(async () => {
    try {
      const packet = await api("search?" + query);
      if (!current()) return;
      if (packet.revision && criteria.capability?.revision && packet.revision !== criteria.capability.revision) {
        clearTimeout(state.transcriptTimer);
        await refreshTranscript(id);
        if (!current()) return;
        throw new Error("대사 데이터가 변경되었습니다. 검색어를 다시 입력하세요.");
      }
      const total = Number.isInteger(packet.total) && packet.total >= 0 ? packet.total : packet.results?.length || 0;
      state.transcriptSearch = { ...state.transcriptSearch, pending: false, packet, total };
      if (criteria.mode === "detail" && page > 0 && page * transcriptPageSize >= total && packet.status === "ready") {
        state.transcriptPage = Math.max(0, Math.ceil(total / transcriptPageSize) - 1);
        requestTranscriptSearch();
        return;
      }
      renderTranscript(false);
    } catch (error) {
      if (!current()) return;
      state.transcriptSearch = { ...state.transcriptSearch, pending: false, error: error.message };
      renderTranscript(false);
    }
  }, wait);
}

function changeTranscriptSearch(wait = 0) {
  state.transcriptPage = 0;
  state.followTranscript = false;
  requestTranscriptSearch(wait);
}

function matchingTranscript() {
  const { segments, relationships } = state.transcript;
  const criteria = transcriptCriteria();
  const query = searchable(criteria.query);
  const search = state.transcriptSearch;
  const cached = state.transcriptMatches;
  if (cached?.segments === segments && cached.key === criteria.key && cached.search === search) return cached;

  const trackNames = new Map(state.tracks.map((track) => [track.id, searchable(track.name)]));
  const records = search.packet?.status === "ready" ? search.packet.results || [] : [];
  const hits = new Map(records.map((record) => [record.cueIndex, record]));
  const detail = criteria.mode === "detail";
  let cues;
  if (detail) {
    const parents = new Map(segments.map((cue) => [cue.sourceIndex, cue]));
    cues = records.flatMap((match, index) => {
      const parent = parents.get(match.cueIndex);
      if (!parent || typeof match.text !== "string" || !Number.isFinite(match.start)
        || !Number.isFinite(match.end) || match.end <= match.start) return [];
      const key = JSON.stringify(["detail", parent.key, match.start, match.end, match.text, index]);
      return [{ ...parent, key, start: match.start, end: match.end, text: match.text, parent, match }];
    }).sort((left, right) => left.start - right.start || left.end - right.end);
  } else {
    cues = criteria.blocked ? [] : segments.filter((cue) => {
      if (state.filter && cue.trackId !== state.filter) return false;
      if (criteria.remote) return hits.has(cue.sourceIndex);
      if (!query) return true;
      return cue.searchText.includes(query) || trackNames.get(cue.trackId)?.includes(query);
    });
  }
  const indexByKey = new Map();
  let latest = 0;
  // Every prefix stores the cue with the latest end, including cues that overlap other tracks.
  const latestEnds = cues.map((cue, index) => {
    indexByKey.set(cue.key, index);
    if (cue.end > cues[latest].end) latest = index;
    return latest;
  });
  const layout = transcriptPages(cues, detail ? null : relationships);
  if (criteria.remote) {
    for (const { entries } of layout.pages) {
      for (const entry of entries) {
        const match = detail ? entry.cue.match : hits.get(entry.cue.sourceIndex);
        if (!match) continue;
        entry.match = match;
        entry.matchKey = JSON.stringify([match.start, match.end, match.text, match.rmsDbfs, match.matchSpans, match.timing]);
        if (detail) {
          const relation = relationships?.get(entry.cue.parent);
          entry.contextKind = relation?.kind;
        }
      }
    }
  }
  state.transcriptMatches = {
    segments, query, criteria, key: criteria.key, search, cues, latestEnds, indexByKey, ...layout,
  };
  return state.transcriptMatches;
}

function renderSearchStatus(criteria, hasSegments) {
  const { mode, capability, invalidRms, minRms, hasInput } = criteria;
  const { pending, packet, error } = state.transcriptSearch;
  ui.searchMode.disabled = !hasSegments;
  ui.searchRms.disabled = !hasSegments || (capability?.rms !== "ready" && minRms === null);
  const queryLabel = mode === "detail" ? "세부 구간 검색" : "대사 검색";
  ui.queryLabel.textContent = queryLabel;
  ui.query.placeholder = queryLabel;
  ui.searchRms.setAttribute("aria-invalid", String(invalidRms));
  let message = "";
  let kind = "";
  if (hasSegments) {
    if (invalidRms) {
      message = "최소 RMS는 -120~0 dBFS로 입력하세요.";
      kind = "error";
    } else if (minRms !== null && capability?.rms !== "ready") {
      message = "이 리뷰에는 RMS 검색 정보가 없습니다. 최소 RMS를 지우고 검색하세요.";
    } else if (mode === "detail" && capability?.detail !== "ready") {
      message = capability?.detail === "running" ? "세부 구간의 시간을 준비하고 있습니다."
        : "이 리뷰에는 세부 구간 시간이 없습니다. 대사 구간 검색을 사용할 수 있습니다.";
    } else if (mode === "detail" && !hasInput) {
      message = "검색어 또는 최소 RMS를 입력해 어절 구간을 찾으세요.";
    } else if (pending || packet?.status === "running") {
      message = "검색 중입니다.";
    } else if (error || packet?.status === "unavailable" || packet?.status === "error") {
      message = error || packet?.error || "검색 결과를 불러오지 못했습니다.";
      kind = "error";
    }
  }
  ui.searchStatus.hidden = !message;
  setStatus(ui.searchStatus, message, kind);
  return Boolean(message);
}

function renderTranscript(keepScroll = true) {
  const {
    status, progress, error, segments, upgradeAvailable, detailUpgradeAvailable, showingPrevious, upgradeError, overlapStatus,
  } = state.transcript;
  const running = status === "running" || state.transcriptBusy;
  const { query, criteria, cues: filtered, pages } = matchingTranscript();
  const detail = criteria.mode === "detail";
  const total = detail ? state.transcriptSearch.total || 0 : filtered.length;
  const lastPage = detail ? Math.max(0, Math.ceil(total / transcriptPageSize) - 1) : pages.length - 1;
  state.transcriptPage = clamp(state.transcriptPage, 0, lastPage);
  const { first, entries: page } = detail
    ? { first: state.transcriptPage * transcriptPageSize, entries: pages[0].entries }
    : pages[state.transcriptPage];
  ui.transcriptPages.hidden = lastPage === 0;
  ui.transcriptPrevious.disabled = state.transcriptPage === 0;
  ui.transcriptNext.disabled = state.transcriptPage === lastPage;
  ui.transcriptList.start = first + 1;
  ui.transcriptList.setAttribute("aria-label", detail ? "세부 구간 목록" : "대사 목록");
  const pageRange = total
    ? `${countFormat.format(first + 1)}–${countFormat.format(Math.min(total, first + (page.length || transcriptPageSize)))} / ${countFormat.format(total)}`
    : "";
  if (ui.transcriptPageRange.textContent !== pageRange) ui.transcriptPageRange.textContent = pageRange;
  const ready = Boolean(state.session);
  const switching = state.linkLoading || (ready && !reviewMatchesUrl());
  const blockNew = !state.sharedReviewId && (state.gateBusy || switching || gateDirty());
  const canUpgrade = status === "ready" && (upgradeAvailable || detailUpgradeAvailable) && !state.sharedReviewId;
  if (status === "ready" && state.transcript.inputPolicy === "gate-enabled-v1") {
    ui.transcriptMethod.textContent = "각 트랙의 활성 구간만 잘라 음성 인식한 결과입니다.";
  } else if (showingPrevious || status === "ready") {
    ui.transcriptMethod.textContent = "이전 전사에서 현재 게이트에 해당하는 대사를 표시합니다.";
  } else {
    ui.transcriptMethod.textContent = "각 트랙의 활성 구간만 잘라 음성 인식합니다.";
  }
  ui.transcribe.disabled = Boolean(state.sharedReviewId) || !ready || running || (status === "ready" && !canUpgrade) || blockNew;
  if (running) ui.transcribe.textContent = "전사 중";
  else if (canUpgrade) ui.transcribe.textContent = detailUpgradeAvailable ? "세부 정보 포함해 다시 전사" : "활성 구간만 다시 전사";
  else ui.transcribe.textContent = status === "ready" ? "전사 완료" : status === "error" ? "다시 전사" : "전사 시작";
  ui.query.disabled = !segments.length;
  ui.filters.querySelectorAll("button").forEach((button) => { button.disabled = !segments.length; });
  ui.overlapStatus.hidden = overlapStatus !== "running";
  ui.overlapDescription.hidden = detail || !state.transcript.hasOverlapCandidates;
  const searchFeedback = renderSearchStatus(criteria, Boolean(segments.length));
  ui.transcriptSummary.textContent = detail && segments.length
    ? (state.transcriptSearch.packet?.status === "ready" ? `${countFormat.format(total)}개 세부 구간 · 원본 시간` : "어절 시간 검색")
    : segments.length
    ? `${countFormat.format(filtered.length)}개 대사${filtered.length !== segments.length ? " / " + countFormat.format(segments.length) : ""} · 원본 시간`
    : "한국어 음성 인식";

  let message = "";
  let kind = "";
  if (state.sharedReviewId && !ready) {
    message = state.sharedLoadError || "공유 리뷰를 불러오는 중입니다.";
    if (state.sharedLoadError) kind = "error";
  } else if (status === "loading") {
    message = "공유된 대사를 불러오는 중입니다.";
  } else if (!ready) {
    message = "RMS를 분석하고 게이트를 확인한 뒤 전사 시작을 누르세요.";
  } else if (running) {
    const percent = status === "running" && Number.isFinite(progress) ? ` · ${Math.floor(progress * 100)}%` : "";
    message = `게이트 활성 구간 전사 중${percent}`;
    if (showingPrevious || canUpgrade) message += " · 완료될 때까지 기존 대사를 검색할 수 있습니다.";
    else if (segments.length) message += " · 현재까지 전사된 대사를 검색할 수 있습니다.";
  } else if (status === "error") {
    message = state.sharedReviewId
      ? "공유된 대사를 불러오지 못했습니다. 페이지를 새로고침해 다시 시도하세요."
      : error || "한국어 전사를 완료하지 못했습니다.";
    kind = "error";
  } else if (canUpgrade && upgradeError) {
    message = `재전사를 완료하지 못했습니다. 기존 대사는 계속 검색할 수 있습니다. ${upgradeError}`;
    kind = "error";
  } else if (canUpgrade) {
    message = detailUpgradeAvailable ? "재전사하면 어절별 시간 정보를 추가할 수 있습니다."
      : "이전 방식으로 전사한 결과입니다. 현재 게이트의 활성 구간만 다시 전사할 수 있습니다.";
  } else if (status === "ready" && !segments.length) {
    message = "게이트 활성 구간에서 전사된 대사가 없습니다.";
  } else if (status === "idle") {
    if (state.sharedReviewId) message = "공유된 대사가 없습니다.";
    else message = blockNew ? "" : "현재 적용된 게이트에서 대사를 찾으려면 전사 시작을 누르세요.";
  }
  if (ready && blockNew) {
    let notice = "새 설정을 적용하거나 적용값으로 되돌린 뒤 전사할 수 있습니다.";
    if (switching) notice = "선택한 분석을 연 뒤 전사할 수 있습니다.";
    else if (segments.length) notice = "표시된 대사는 현재 적용된 게이트의 결과입니다. 새 설정을 적용한 뒤 전사할 수 있습니다.";
    message = [message, notice].filter(Boolean).join(" ");
    if (!kind) kind = "draft";
  }
  if (segments.length && !filtered.length && !searchFeedback) {
    const noMatches = detail ? "현재 검색 조건에 맞는 세부 구간이 없습니다."
      : running && !showingPrevious && !canUpgrade ? "현재까지 전사된 대사에서 일치하는 내용을 찾지 못했습니다."
      : "현재 검색 조건에 맞는 대사가 없습니다.";
    message = [message, noMatches].filter(Boolean).join(" ");
  }
  ui.transcriptWait.hidden = !message;
  setStatus(ui.transcriptStatus, message, kind);
  updateProgress(ui.transcriptProgress, progress, running);
  ui.transcriptList.hidden = !filtered.length;

  if (state.renderedQuery === query && page.length === state.visibleCues.length
    && page.every((entry, index) => {
      const previous = state.visibleCues[index];
      return entry.cue.key === previous.cue.key && entry.kind === previous.kind && entry.indented === previous.indented
        && entry.primary?.key === previous.primary?.key && entry.rank === previous.rank && entry.rmsDbfs === previous.rmsDbfs
        && entry.linksKey === previous.linksKey && entry.throughOtherCues === previous.throughOtherCues
        && entry.matchKey === previous.matchKey && entry.contextKind === previous.contextKind;
    })) return;

  state.renderedQuery = query;
  const scroll = keepScroll ? ui.transcriptList.scrollTop : 0;
  const activeElement = document.activeElement;
  const focusedCue = state.visibleCues.find((item) => item.button === activeElement)?.cue.key;
  const tracks = new Map(state.tracks.map((track) => [track.id, track]));
  state.visibleCues = page.map((entry) => cueElement(entry, tracks, query));
  ui.transcriptList.replaceChildren(...state.visibleCues.map((item) => item.row));
  if (focusedCue) {
    state.visibleCues.find((item) => item.cue.key === focusedCue)?.button.focus({ preventScroll: true });
  }
  ui.transcriptList.scrollTop = scroll;
  state.activeCue = null;
  highlightCue();
}

function moveTranscriptPage(direction) {
  state.followTranscript = false;
  state.transcriptPage += direction;
  const previousFocus = document.activeElement;
  if (ui.searchMode.value === "detail") requestTranscriptSearch();
  else renderTranscript(false);
  if (previousFocus === ui.transcriptNext && ui.transcriptNext.disabled) ui.transcriptPrevious.focus();
  if (previousFocus === ui.transcriptPrevious && ui.transcriptPrevious.disabled) ui.transcriptNext.focus();
}

function transcriptPosition(time = state.time) {
  const { cues, latestEnds, indexByKey } = state.transcriptMatches;
  let low = 0;
  let high = cues.length;
  while (low < high) {
    const middle = (low + high) >>> 1;
    if (cues[latestEnds[middle]].end <= time) low = middle + 1;
    else high = middle;
  }
  const selected = state.selectedCue;
  const selectedIndex = selected && selected.start <= time && time < selected.end
    ? indexByKey.get(selected.key) : undefined;
  let current = selectedIndex ?? (cues[low]?.start <= time ? low : -1);
  if (selectedIndex === undefined && current >= 0) {
    const relation = state.transcript.relationships?.get(cues[current]);
    const primary = relation?.group.primary;
    if (relation?.kind === "candidate") {
      const ranked = relation.group.members.find(({ cue }) => (
        cue.start <= time && time < cue.end && indexByKey.has(cue.key)
      ));
      if (ranked) current = indexByKey.get(ranked.cue.key);
    } else if (primary && relation.kind !== "primary" && primary.start <= time && time < primary.end) {
      current = indexByKey.get(primary.key) ?? current;
    }
  }
  return { current, upcoming: low };
}

function transcriptLocation(index) {
  const { cues, locations, criteria } = state.transcriptMatches;
  const location = locations.get(cues[index]?.key);
  return location && criteria.mode === "detail" ? { ...location, page: state.transcriptPage } : location;
}

function transcriptButton(index) {
  const location = transcriptLocation(index);
  return location?.page === state.transcriptPage ? state.visibleCues[location.row]?.button : undefined;
}

function highlightCue(current = transcriptPosition().current) {
  const next = transcriptButton(current);
  if (state.activeCue === next) return;
  state.activeCue?.removeAttribute("aria-current");
  next?.setAttribute("aria-current", "true");
  state.activeCue = next;
}

function syncTranscript(seeked = false, time = state.time) {
  const { cues, latestEnds, indexByKey } = state.transcriptMatches;
  if (!cues.length) return;
  const { current, upcoming } = transcriptPosition(time);
  const previousButton = state.activeCue;
  const selected = state.selectedCue;
  const inLeadIn = selected && selected.start - transcriptLeadInSeconds <= time && time < selected.start;
  let target = inLeadIn ? indexByKey.get(selected.key) ?? current : current;
  if (seeked && target < 0) {
    const previous = latestEnds[upcoming - 1];
    target = upcoming;
    if (previous !== undefined && (upcoming === cues.length
      || time - cues[previous].end <= cues[upcoming].start - time)) target = previous;
  }
  const reveal = state.followTranscript || seeked;
  if (reveal && target >= 0) {
    const { page } = transcriptLocation(target);
    if (page !== state.transcriptPage) {
      state.transcriptPage = page;
      renderTranscript(false);
    }
  }
  highlightCue(time === state.time ? current : transcriptPosition().current);
  if (!reveal || (!seeked && previousButton === state.activeCue)) return;
  const button = transcriptButton(target);
  if (!button) return;
  const list = ui.transcriptList;
  const box = button.getBoundingClientRect();
  const top = box.top - list.getBoundingClientRect().top;
  if (top < 0 || top + box.height > list.clientHeight) {
    list.scrollTop += top - (list.clientHeight - box.height) / 2;
  }
}

function updateTranscript(packet) {
  const segments = (packet.segments || []).flatMap((segment, sourceIndex) => {
    if (typeof segment?.text !== "string" || !segment.text.trim() || !Number.isFinite(segment.start)
      || !Number.isFinite(segment.end) || segment.end <= segment.start) return [];
    const text = segment.text.trim().normalize("NFC");
    const key = JSON.stringify([segment.trackId, segment.start, segment.end, text, sourceIndex]);
    return [{ ...segment, text, key, sourceIndex, searchText: searchable(text) }];
  }).sort((left, right) => left.start - right.start || left.end - right.end);
  const first = state.transcript.segments.length === 0;
  const relationships = transcriptRelationships(segments, packet.groups);
  const hasOverlapCandidates = [...relationships.values()].some(({ kind }) => kind === "candidate");
  state.transcript = { ...packet, segments, relationships, hasOverlapCandidates };
  requestTranscriptSearch();
  syncTranscript(first);
}

function showTranscriptError(error) {
  state.transcript = { ...state.transcript, status: "error", error: error.message, overlapStatus: undefined };
  renderTranscript();
}

async function refreshTranscript(id, transcriptRequest = state.transcriptRequest) {
  const isCurrent = () => transcriptRequest === state.transcriptRequest && id === state.reviewId;
  try {
    const packet = await api("transcripts?id=" + encodeURIComponent(id));
    if (!isCurrent()) return;
    updateTranscript(packet);
    if (packet.status === "running" || (!state.sharedReviewId && (
      packet.overlapStatus === "running" || packet.search?.detail === "running"
    ))) {
      const interval = state.session.duration >= 3600 ? 3500 : 1600;
      state.transcriptTimer = setTimeout(() => refreshTranscript(id, transcriptRequest), interval);
    }
  } catch (error) {
    if (!isCurrent()) return;
    showTranscriptError(error);
  }
}

async function startTranscript() {
  const id = state.reviewId;
  if (state.sharedReviewId || !state.session || !id || ui.transcribe.disabled || state.gateBusy || state.linkLoading || gateDirty()
    || !reviewMatchesUrl()) return;
  clearTimeout(state.transcriptTimer);
  const request = ++state.transcriptRequest;
  state.transcriptBusy = true;
  renderTranscript();
  try {
    await api("transcribe", { id });
  } catch (error) {
    if (request === state.transcriptRequest) {
      state.transcriptBusy = false;
      showTranscriptError(error);
    }
    return;
  }
  if (request !== state.transcriptRequest) return;
  state.transcriptBusy = false;
  refreshTranscript(id, request);
}

ui.form.addEventListener("submit", (event) => {
  event.preventDefault();
  startAnalysis();
});
ui.source.addEventListener("change", () => selectPreset("full"));
ui.openFull.addEventListener("click", () => {
  if (!state.session) return;
  ui.source.value = state.session.sourceId;
  selectPreset("full");
  startAnalysis();
});
for (const button of presetButtons) {
  button.addEventListener("click", () => {
    const preset = button.dataset.preset;
    selectPreset(preset, preset !== "custom");
    if (preset === "custom") ui.start.focus();
  });
}
ui.gateRestore.addEventListener("click", () => setGateDraft(state.gateApplied));
ui.gateDefaults.addEventListener("click", () => setGateDraft(state.gateDefaults));
ui.gateApply.addEventListener("click", applyGate);
ui.overlapDemoRun.addEventListener("click", () => updateOverlapDemo("historical"));
ui.overlapDemoLive.addEventListener("click", () => updateOverlapDemo("live"));
ui.overlapDemoLiveMissing.addEventListener("click", () => updateOverlapDemo("live", { missingOnly: true }));
ui.overlapDemoRetry.addEventListener("click", () => updateOverlapDemo("live", { retryFailed: true }));
ui.overlapDemoFilters.addEventListener("click", (event) => {
  const button = event.target.closest("button[data-case-scope]");
  if (!button) return;
  overlapDemo.scope = button.dataset.caseScope;
  renderOverlapScope();
});
for (const [mode, button] of [["a", ui.overlapDemoPreviewA], ["b", ui.overlapDemoPreviewB]]) {
  button.addEventListener("click", () => {
    if (overlapDemo.preview) previewOverlapCase(overlapDemo.preview.item, mode);
  });
}
ui.overlapDemoClose.addEventListener("click", closeOverlapPreview);
ui.play.addEventListener("click", togglePlayback);
byId("back-five").addEventListener("click", () => seek(state.time - 5));
byId("forward-five").addEventListener("click", () => seek(state.time + 5));
ui.scrub.addEventListener("input", () => seek(Number(ui.scrub.value)));
ui.gate.addEventListener("change", () => {
  syncPlaybackGate();
  updatePlayhead();
});
ui.zoomOut.addEventListener("click", () => zoomBy(0.5));
ui.zoomIn.addEventListener("click", () => zoomBy(2));
ui.previousView.addEventListener("click", () => shiftView(-1));
ui.nextView.addEventListener("click", () => shiftView(1));
for (const control of [ui.intervalTrack, ui.intervalKind]) {
  control.addEventListener("change", () => {
    state.intervalPage = 0;
    renderIntervals();
  });
}
for (const [button, direction, other] of [[ui.intervalPrevious, -1, ui.intervalNext], [ui.intervalNext, 1, ui.intervalPrevious]]) {
  button.addEventListener("click", () => {
    const hadFocus = document.activeElement === button;
    state.intervalPage += direction;
    renderIntervals();
    if (hadFocus && button.disabled) other.focus();
  });
}
ui.transcribe.addEventListener("click", startTranscript);
ui.transcriptPrevious.addEventListener("click", () => moveTranscriptPage(-1));
ui.transcriptNext.addEventListener("click", () => moveTranscriptPage(1));
ui.query.addEventListener("input", () => changeTranscriptSearch(180));
ui.searchRms.addEventListener("input", () => changeTranscriptSearch(180));
ui.searchMode.addEventListener("change", () => changeTranscriptSearch());
for (const event of ["wheel", "touchmove"]) {
  ui.transcriptList.addEventListener(event, () => { state.followTranscript = false; }, { passive: true });
}
document.addEventListener("keydown", (event) => {
  if (!state.session || event.target.closest?.("input, select, textarea, button, a, summary, [contenteditable=true]")) return;
  if (event.code === "Space") {
    event.preventDefault();
    if (!event.repeat) togglePlayback();
  } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
    event.preventDefault();
    seek(state.time + (event.key === "ArrowLeft" ? -5 : 5));
  }
});
new ResizeObserver(drawTimeline).observe(ui.ruler);

function openLinkedReview() {
  const url = new URL(location.href);
  const id = state.sharedReviewId || url.searchParams.get("id");
  if (state.sharedReviewId) {
    if (url.searchParams.get("id") !== id) {
      url.searchParams.set("id", id);
      history.replaceState(null, "", url);
    }
    if (state.reviewId === id || state.linkLoading) return;
    state.sharedLoadError = "";
  }
  if (!id) {
    selectPreset("full");
    startAnalysis();
    return;
  }
  const request = ++state.reviewRequest;
  state.linkLoading = true;
  state.gateBusy = false;
  state.gateError = "";
  renderGateControls();
  renderTranscript();
  if (state.sharedReviewId) drawEmpty("공유 리뷰를 불러오는 중입니다.");
  else markAnalysisBusy();
  loadReview(id, request, { fromLink: true })
    .catch((error) => showAnalysisError(error, request))
    .finally(() => {
      if (request !== state.reviewRequest) return;
      state.linkLoading = false;
      renderGateControls();
      renderTranscript();
    });
}

function configureSharedReview(id) {
  state.sharedReviewId = id;
  document.body.classList.add("shared-review");
  document.querySelectorAll("[data-local-review]").forEach((element) => { element.hidden = true; });
  const home = byId("review-home");
  home.href = "./";
  home.setAttribute("aria-label", "APPA 공유 리뷰");
  byId("bar-location").textContent = "공유 리뷰";
  byId("review-title").textContent = "공유 리뷰";
  byId("review-description").textContent = "대사를 검색하고 결과를 누르면 해당 지점부터 재생됩니다.";
  const transcriptTitle = byId("transcript-title");
  transcriptTitle.textContent = "대사 검색";
  byId("shared-search").hidden = false;
  if (location.hash === "#transcript-title") {
    requestAnimationFrame(() => transcriptTitle.scrollIntoView());
  }
  openLinkedReview();
}

async function init() {
  try {
    const data = await api("sources");
    state.gateDefaults = gateSettings(data.gateDefaults, fallbackGateDefaults);
    if (typeof data.sharedReviewId === "string" && data.sharedReviewId) {
      configureSharedReview(data.sharedReviewId);
      return;
    }
    state.sources = (data.sources || []).filter((source) => source?.duration > 0);
    ui.source.replaceChildren(...state.sources.map((source) => {
      return new Option(source.label, source.id);
    }));
    if (state.sources.some((source) => source.id === data.defaultSourceId)) {
      ui.source.value = data.defaultSourceId;
    }
    ui.source.disabled = !state.sources.length;
    selectPreset("full");
    if (new URL(location.href).searchParams.has("id")) {
      openLinkedReview();
    } else if (state.sources.length) {
      startAnalysis();
    } else {
      ui.source.append(new Option("사용할 원본 없음", ""));
      setStatus(ui.status, "사용할 수 있는 원본 오디오가 없습니다.", "error");
      drawEmpty("원본 오디오를 찾을 수 없습니다.", "프로젝트 샘플과 오디오 프록시 경로를 확인하세요.");
    }
  } catch (error) {
    ui.source.replaceChildren(new Option("원본 목록을 불러올 수 없음", ""));
    if (new URL(location.href).searchParams.has("id")) {
      openLinkedReview();
      return;
    }
    setStatus(ui.status, error.message, "error");
    drawEmpty("원본을 불러오지 못했습니다.", "페이지를 새로고침해 다시 시도하세요.");
  } finally {
    window.addEventListener("popstate", openLinkedReview);
  }
}

buildGateControls();
init();
