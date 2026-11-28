// Runs inside music.youtube.com. Reads the player state and forwards it to the
// background worker, which relays it to the terminal app over WebSocket.
// Also executes commands (next / prev / playpause / seek / shuffle / repeat) coming back.

const POLL_MS = 500;
let port = null;
let timer = null;

const $ = (sel, root = document) => root.querySelector(sel);

function connect() {
  try {
    port = chrome.runtime.connect({ name: "ytm" });
  } catch {
    // Extension was reloaded/removed: this script is orphaned, stop polling.
    clearInterval(timer);
    port = null;
    return;
  }
  port.onMessage.addListener(handleCommand);
  port.onDisconnect.addListener(() => {
    port = null;
  });
}

function getVideo() {
  return $("video.html5-main-video") || $("video");
}

// --- Song timing -----------------------------------------------------------
// When one song flows into the next, YouTube Music keeps playing the same
// video stream, so video.currentTime keeps counting from earlier songs.
// The page's seek slider always shows the right position for the current
// song, but only in whole seconds. So we use the slider to work out where the
// song starts in the stream (`offset`) and the video clock for precision.

let offset = null; // seconds into the video stream where the current song starts
let observedSlider = null;
let observedVideo = null;
let ignoreUntil = 0; // right after a seek the slider can briefly show the old time
let timingSource = "video"; // reported to the hub, handy for debugging
const sliderObserver = new MutationObserver(() => updateOffset());

// Known progress bars, newest layout first. The last resort matches any slider
// whose spoken value contains a time like "1:23" (works in any language).
const SLIDER_SELECTORS = [
  "input.ytMusicMiniPlayerProgressBar",
  "ytmusic-player-bar #progress-bar",
  "ytmusic-player-page #progress-bar",
];

function getSlider() {
  for (const sel of SLIDER_SELECTORS) {
    for (const el of document.querySelectorAll(sel)) if (sliderValues(el)) return el;
  }
  for (const el of document.querySelectorAll('[role="slider"], input[type="range"]')) {
    if (/\d:\d\d/.test(el.getAttribute("aria-valuetext") || "") && sliderValues(el)) return el;
  }
  return null;
}

function sliderValues(slider) {
  if (!slider) return null;
  const value = Number(slider.getAttribute("aria-valuenow") ?? slider.value);
  const max = Number(slider.getAttribute("aria-valuemax") ?? slider.max);
  return Number.isFinite(value) && max > 0 ? { value, max } : null;
}

function updateOffset() {
  const video = getVideo();
  const s = sliderValues(observedSlider);
  if (!video || !s || performance.now() < ignoreUntil) return;
  // The slider shows whole seconds and never runs ahead of the video, so
  // (video time − slider value) is always at or just above the real offset.
  // Keep the smallest value seen; start over if it jumps (new song or seek).
  const d = video.currentTime - s.value;
  offset = offset === null || Math.abs(d - offset) > 2 ? d : Math.min(offset, d);
}

// Last resort when the page has no readable progress bar: remember where the
// video clock was when the song changed.
let fallbackKey = null;
let fallbackStart = 0;

function readTiming(video, songKey) {
  const slider = getSlider();
  if (slider !== observedSlider) {
    // Update the offset the moment the slider ticks, for best precision.
    sliderObserver.disconnect();
    if (slider) sliderObserver.observe(slider, { attributes: true, attributeFilter: ["aria-valuenow", "value"] });
    observedSlider = slider;
    offset = null;
  }
  if (video && video !== observedVideo) {
    // Seeking inside a song doesn't move where the song starts, so just pause
    // offset updates until the slider has caught up.
    video.addEventListener("seeking", () => (ignoreUntil = performance.now() + 1500));
    observedVideo = video;
  }
  if (songKey !== fallbackKey) {
    fallbackKey = songKey;
    // A fresh video (skip/new tab) starts near 0; a song flowing on from the
    // previous one starts wherever the clock is now.
    fallbackStart = video && video.currentTime > 5 ? video.currentTime : 0;
  }
  updateOffset();

  const s = sliderValues(slider);
  if (!video) {
    timingSource = s ? "slider-only" : "none";
    return { position: s ? s.value : 0, duration: s ? s.max : 0 };
  }

  let start, duration;
  if (s && offset !== null) {
    timingSource = "slider";
    start = offset;
    duration = s.max;
  } else {
    timingSource = "song-change";
    start = fallbackStart;
    duration = Number.isFinite(video.duration) ? Math.max(0, video.duration - start) : 0;
  }
  let position = video.currentTime - start;
  position = Math.max(0, duration ? Math.min(position, duration) : position);
  return { position, duration, start };
}

function readState() {
  const video = getVideo();
  const md = navigator.mediaSession?.metadata;
  const bar = $("ytmusic-player-bar");

  let title = md?.title || $(".title", bar || document)?.textContent?.trim() || "";
  let artist = md?.artist || "";
  let album = md?.album || "";

  // Fallback: player-bar byline looks like "Artist • Album • 2021"
  if (!artist && bar) {
    const parts = ($(".byline", bar)?.textContent || "").split("•").map((s) => s.trim());
    artist = parts[0] || "";
    album = album || parts[1] || "";
  }

  const { position, duration } = readTiming(video, `${title}\u0000${artist}`);

  return {
    type: "state",
    title,
    artist,
    album,
    artwork: md?.artwork?.at(-1)?.src || "",
    position,
    duration,
    playing: video ? !video.paused && !video.ended : false,
    shuffle: shuffleOn(findButton("shuffle")),
    repeat: repeatMode(findButton("repeat")),
    timing: timingSource, // how position was worked out (for debugging)
    ext: 4, // content-script revision, so we can tell if a reload is needed
  };
}

function sendState() {
  if (!port) connect();
  if (!port) return;
  try {
    port.postMessage(readState());
  } catch {
    port = null;
  }
}

function click(el) {
  if (el) {
    el.click();
    return true;
  }
  return false;
}

// Player buttons, newest YouTube Music layout first. Class names are used
// rather than aria-labels because labels change with the page language.
const BUTTONS = {
  next: [".ytmusicPlayerControlsNextButton button", "ytmusic-player-bar .next-button"],
  prev: [".ytmusicPlayerControlsPreviousButton button", "ytmusic-player-bar .previous-button"],
  playpause: [".ytmusicPlayerControlsPlayPauseButton button", "ytmusic-player-bar #play-pause-button"],
  shuffle: [".ytmusicPlayerControlsShuffleButton button", "ytmusic-player-bar .shuffle"],
  repeat: [".ytmusicPlayerControlsRepeatButton button", "ytmusic-player-bar .repeat"],
};

// Shuffle is a plain toggle: true / false, or null if the page doesn't say.
function shuffleOn(btn) {
  const pressed = btn?.getAttribute("aria-pressed");
  return pressed === "true" ? true : pressed === "false" ? false : null;
}

// Repeat cycles off -> all -> one. aria-pressed only tells "off" apart, so the
// label decides between "all" and "one" (English and most languages use "1"
// or "one"); anything else that's pressed counts as "all".
function repeatMode(btn) {
  if (!btn) return null;
  const label = (btn.getAttribute("aria-label") || btn.title || "").toLowerCase();
  const pressed = btn.getAttribute("aria-pressed");
  if (pressed === "false") return "off";
  if (/\bone\b|1/.test(label)) return "one";
  if (pressed === "true" || /\ball\b/.test(label)) return "all";
  return /\boff\b/.test(label) ? "off" : null;
}

function findButton(kind) {
  for (const sel of BUTTONS[kind]) {
    const matches = [...document.querySelectorAll(sel)];
    // If the page has more than one player (mini + full screen), prefer the visible one.
    const el = matches.find((e) => e.offsetParent !== null) || matches[0];
    if (el) return el;
  }
  return null;
}

function handleCommand(msg) {
  const video = getVideo();

  switch (msg.cmd) {
    case "next":
      click(findButton("next"));
      break;
    case "prev":
      click(findButton("prev"));
      break;
    case "shuffle":
      click(findButton("shuffle"));
      break;
    case "repeat":
      click(findButton("repeat"));
      break;
    case "playpause":
      if (!click(findButton("playpause")) && video) {
        video.paused ? video.play() : video.pause();
      }
      break;
    case "seek":
      if (video && typeof msg.position === "number") {
        // Positions are relative to the song; add where it starts in the stream.
        video.currentTime = Math.max(0, msg.position) + readTiming(video, fallbackKey).start;
      }
      break;
  }
  // Push fresh state right away so the terminal feels responsive.
  setTimeout(sendState, 150);
}

connect();
timer = setInterval(sendState, POLL_MS);
