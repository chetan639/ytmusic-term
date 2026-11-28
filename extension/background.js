// Relays messages between YouTube Music tabs (content.js) and the terminal app.
// The steady stream of port messages from content.js keeps this worker alive.

const WS_URL = "ws://127.0.0.1:8765";
const RETRY_MS = 2000;

let ws = null;
let lastAttempt = 0;

const tabs = new Map(); // port -> last state from that tab
let activePort = null; // the tab commands are sent to
let lastState = null;

function ensureSocket() {
  if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return;
  if (Date.now() - lastAttempt < RETRY_MS) return;
  lastAttempt = Date.now();

  ws = new WebSocket(WS_URL);
  ws.onopen = () => {
    if (lastState) ws.send(JSON.stringify(lastState));
  };
  ws.onmessage = (ev) => {
    let msg;
    try {
      msg = JSON.parse(ev.data);
    } catch {
      return;
    }
    if (activePort) activePort.postMessage(msg);
  };
  ws.onclose = () => {
    ws = null;
  };
  ws.onerror = () => {}; // onclose follows; we retry on the next tick
}

function send(obj) {
  if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(obj));
}

// If several YT Music tabs are open, follow the one that is actually playing.
function pickActive(port, state) {
  const current = activePort && tabs.get(activePort);
  if (!activePort || (state.playing && !(current && current.playing))) {
    activePort = port;
  }
}

chrome.runtime.onConnect.addListener((port) => {
  if (port.name !== "ytm") return;
  tabs.set(port, null);

  port.onMessage.addListener((state) => {
    tabs.set(port, state);
    pickActive(port, state);
    ensureSocket();
    if (port === activePort) {
      lastState = state;
      send(state);
    }
  });

  port.onDisconnect.addListener(() => {
    tabs.delete(port);
    if (port === activePort) {
      activePort = tabs.keys().next().value || null;
      if (!activePort) {
        lastState = null;
        send({ type: "disconnected" });
      }
    }
  });
});
