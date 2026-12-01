// ==UserScript==
// @name         SAO 練功排隊通知器 (本機 -> Discord)
// @namespace    https://github.com/liangzhongyi-code/sao-queue-notifier
// @version      1.1.0
// @description  自動讀取 Snored Art Online 練功排隊順位，透過本機 WebSocket 回報給 Windows 桌面版或 Docker 機器人並推播至 Discord
// @match        https://dev-sao.potato-proxy.com/*
// @downloadURL  https://raw.githubusercontent.com/liangzhongyi-code/sao-queue-notifier/main/tampermonkey/sao-queue-reporter.user.js
// @updateURL    https://raw.githubusercontent.com/liangzhongyi-code/sao-queue-notifier/main/tampermonkey/sao-queue-reporter.user.js
// @run-at       document-idle
// @grant        none
// ==/UserScript==

(() => {
  "use strict";

  // 若你有修改本機埠號，請同步修改這裡
  const WS_URL = "ws://127.0.0.1:18765";
  const HEARTBEAT_MS = 15000;
  const MUTATION_THROTTLE_MS = 2000;
  const RECONNECT_MS = 5000;

  if (typeof window.__stopQueueReporter === "function") {
    window.__stopQueueReporter();
  }

  let ws = null;
  let stopped = false;
  let lastSendTs = 0;
  let lastPosSent = undefined;
  let heartbeatTimer = null;
  let reconnectTimer = null;

  const readState = () => {
    const full = (document.body?.innerText || "").replace(/\s+/g, " ").trim();
    const m =
      full.match(/(?:練功排隊|排隊中?|目前順位|排隊順位)\s*第?\s*(\d+)\s*位/) ||
      (full.includes("排隊") ? full.match(/第\s*(\d+)\s*位/) : null);
    const snippet = m
      ? full.slice(Math.max(0, m.index - 15), m.index + 55)
      : full.slice(0, 140);
    return {
      pos: m ? m[1] : "",
      raw: snippet,
      title: document.title || "",
      href: location.href,
    };
  };

  const send = (reason = "tick") => {
    if (stopped || !ws || ws.readyState !== WebSocket.OPEN) return;
    const now = Date.now();
    const state = readState();
    const posChanged = state.pos !== lastPosSent;

    if (reason === "mutation" && !posChanged && now - lastSendTs < MUTATION_THROTTLE_MS) {
      return;
    }

    lastSendTs = now;
    lastPosSent = state.pos;
    try {
      ws.send(JSON.stringify(state));
    } catch {
      // 交給 onclose 重連
    }
  };

  const scheduleReconnect = () => {
    if (stopped || reconnectTimer) return;
    reconnectTimer = setTimeout(() => {
      reconnectTimer = null;
      connect();
    }, RECONNECT_MS);
  };

  const connect = () => {
    if (stopped) return;
    try {
      ws = new WebSocket(WS_URL);
    } catch {
      scheduleReconnect();
      return;
    }

    ws.onopen = () => {
      lastPosSent = undefined;
      console.log(`[SAO Queue Notifier] 已連線至 ${WS_URL}`);
      send("init");
    };

    ws.onclose = () => {
      ws = null;
      scheduleReconnect();
    };

    ws.onerror = () => {
      try {
        ws?.close();
      } catch {
        // ignore
      }
    };
  };

  const mo = new MutationObserver(() => send("mutation"));
  const startObserver = () => {
    if (!document.body) {
      setTimeout(startObserver, 500);
      return;
    }
    mo.observe(document.body, {
      childList: true,
      subtree: true,
      characterData: true,
    });
  };

  const onVisibilityChange = () => {
    if (document.visibilityState === "visible") {
      send("visible");
    }
  };

  startObserver();
  heartbeatTimer = setInterval(() => send("tick"), HEARTBEAT_MS);
  document.addEventListener("visibilitychange", onVisibilityChange);
  connect();

  window.__stopQueueReporter = () => {
    stopped = true;
    mo.disconnect();
    clearInterval(heartbeatTimer);
    clearTimeout(reconnectTimer);
    document.removeEventListener("visibilitychange", onVisibilityChange);
    try {
      ws?.close();
    } catch {
      // ignore
    }
    console.log("[SAO Queue Notifier] 排隊回報器已停止");
  };
})();
