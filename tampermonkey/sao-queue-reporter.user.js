// ==UserScript==
// @name         SAO 練功排隊通知器 (本機 -> Discord)
// @namespace    https://github.com/liangzhongyi-code/sao-queue-notifier
// @version      1.3.0
// @description  自動讀取 Snored Art Online 練功排隊順位、角色發呆訊息、「我還在」確認彈窗與秘境瘴氣倒數，透過本機 WebSocket 回報並推播至 Discord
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
  const IDLE_DEBOUNCE_MS = 5000;

  const IDLE_REGEX = /(?:離線太久|角色開始發呆|開始發呆|閒置過久|即將被踢)/;
  const IDLE_COUNT_REGEX = /(?:離線太久，角色開始發呆|角色開始發呆|離線太久)/g;
  const STILL_HERE_REGEX = /我還在/;
  const SECRET_REALM_NAME_REGEX = /第\s*\d+\s*層\s*[·・•\-]\s*[^\s]{0,24}[秘祕]境[^\s]{0,12}/;
  const SECRET_REALM_TIMER_REGEX = /(瘴氣|毒霧|瘴毒|詛咒|侵蝕|寒氣|秘境倒數)\s*[：:]?\s*(\d{1,2}:\d{2}(?::\d{2})?)/;
  const SECRET_REALM_LV_TIMER_REGEX =
    /Lv\s*\d+(?:\s*[-~]\s*\d+)?\s+([\u4e00-\u9fffA-Za-z]{1,8})\s*[：:]?\s*(\d{1,2}:\d{2}(?::\d{2})?)/;

  if (typeof window.__stopQueueReporter === "function") {
    window.__stopQueueReporter();
  }

  const sessionId = `${Date.now()}-${Math.random().toString(36).slice(2, 7)}`;
  let ws = null;
  let stopped = false;
  let lastSendTs = 0;
  let lastPosSent = undefined;
  let lastIdleEventSent = "";
  let lastSecretRealmActive = false;
  let heartbeatTimer = null;
  let reconnectTimer = null;

  let idleEventSeq = 0;
  let idleEventId = "";
  let idleText = "";
  let lastIdleTriggerTs = 0;
  let lastIdleCount = 0;
  let baselineInitialized = false;
  let stillHereVisible = false;

  const countIdleMatches = (text) => (text.match(IDLE_COUNT_REGEX) || []).length;

  const extractIdleSnippet = (text) => {
    const clean = (text || "").replace(/\s+/g, " ").trim();
    const idx = clean.search(IDLE_REGEX);
    if (idx < 0) return clean.slice(0, 120);
    return clean.slice(Math.max(0, idx - 10), idx + 80).trim();
  };

  const isElementVisible = (el) => {
    if (!el || !el.isConnected) return false;
    const style = window.getComputedStyle(el);
    if (style.display === "none" || style.visibility === "hidden" || style.opacity === "0") {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };

  const findStillHereButtonText = () => {
    const candidates = document.querySelectorAll('button, [role="button"], input[type="button"], input[type="submit"]');
    for (const el of candidates) {
      const label = ((el.innerText || el.textContent || el.value || "") + "").replace(/\s+/g, " ").trim();
      if (label && label.length <= 30 && STILL_HERE_REGEX.test(label) && isElementVisible(el)) {
        return label;
      }
    }
    return "";
  };

  const recordIdleEvent = (snippet) => {
    const now = Date.now();
    if (now - lastIdleTriggerTs < IDLE_DEBOUNCE_MS) return false;
    lastIdleTriggerTs = now;
    idleEventSeq += 1;
    idleEventId = `${sessionId}-${idleEventSeq}`;
    idleText = extractIdleSnippet(snippet || "離線太久，角色開始發呆...");
    return true;
  };

  const checkStillHerePopup = () => {
    const btnLabel = findStillHereButtonText();
    if (btnLabel) {
      if (!stillHereVisible) {
        stillHereVisible = true;
        return recordIdleEvent(`偵測到「${btnLabel}」確認彈窗，請立即切回遊戲點擊！`);
      }
    } else {
      stillHereVisible = false;
    }
    return false;
  };

  const parseTimerSeconds = (timerText) => {
    const parts = (timerText || "").trim().split(":").map((n) => Number.parseInt(n, 10));
    if (parts.some((n) => !Number.isFinite(n) || n < 0)) return null;
    if (parts.length === 2) {
      const [m, s] = parts;
      return s < 60 ? m * 60 + s : null;
    }
    if (parts.length === 3) {
      const [h, m, s] = parts;
      return m < 60 && s < 60 ? h * 3600 + m * 60 + s : null;
    }
    return null;
  };

  const detectSecretRealm = (full) => {
    const nameMatch = full.match(SECRET_REALM_NAME_REGEX);
    const hasSecretWord = Boolean(nameMatch) || /[秘祕]境/.test(full);
    let timerMatch = full.match(SECRET_REALM_TIMER_REGEX);
    if (!timerMatch && hasSecretWord) {
      timerMatch = full.match(SECRET_REALM_LV_TIMER_REGEX);
    }
    if (!timerMatch) return null;

    const label = (timerMatch[1] || "瘴氣").trim();
    const timerText = (timerMatch[2] || "").trim();
    const remainingSec = parseTimerSeconds(timerText);
    if (remainingSec === null) return null;

    return {
      active: true,
      name: nameMatch ? nameMatch[0].replace(/\s+/g, " ").trim() : "秘境",
      label,
      timer_text: timerText,
      remaining_sec: remainingSec,
    };
  };

  const readState = () => {
    checkStillHerePopup();

    const full = (document.body?.innerText || "").replace(/\s+/g, " ").trim();
    const currentIdleCount = countIdleMatches(full);
    if (!baselineInitialized) {
      lastIdleCount = currentIdleCount;
      baselineInitialized = true;
    } else {
      if (currentIdleCount > lastIdleCount) {
        const lastIdx = full.lastIndexOf("發呆");
        const fallbackSnippet =
          lastIdx >= 0
            ? full.slice(Math.max(0, lastIdx - 20), lastIdx + 40)
            : "離線太久，角色開始發呆...";
        recordIdleEvent(fallbackSnippet);
      }
      lastIdleCount = currentIdleCount;
    }

    const secretRealm = detectSecretRealm(full);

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
      idle_event_id: idleEventId,
      idle_text: idleText,
      secret_realm: secretRealm,
    };
  };

  const send = (reason = "tick") => {
    if (stopped || !ws || ws.readyState !== WebSocket.OPEN) return;
    const now = Date.now();
    const state = readState();
    const posChanged = state.pos !== lastPosSent;
    const idleChanged = Boolean(state.idle_event_id) && state.idle_event_id !== lastIdleEventSent;
    const secretRealmActive = Boolean(state.secret_realm && state.secret_realm.active);
    const secretRealmStateChanged = secretRealmActive !== lastSecretRealmActive;

    if (
      reason === "mutation" &&
      !posChanged &&
      !idleChanged &&
      !secretRealmStateChanged &&
      now - lastSendTs < MUTATION_THROTTLE_MS
    ) {
      return;
    }

    lastSendTs = now;
    lastPosSent = state.pos;
    lastSecretRealmActive = secretRealmActive;
    if (state.idle_event_id) {
      lastIdleEventSent = state.idle_event_id;
    }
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

  const handleMutations = (mutations) => {
    if (checkStillHerePopup()) {
      send("idle");
      return;
    }

    let newIdleSnippet = "";
    for (const mut of mutations) {
      if (mut.type === "childList" && mut.addedNodes.length > 0) {
        for (const node of mut.addedNodes) {
          const t = (node.textContent || "").trim();
          // 單則系統訊息通常較短，避免整個日誌容器重繪時誤抓歷史紀錄
          if (t && t.length <= 240 && IDLE_REGEX.test(t)) {
            newIdleSnippet = t;
            break;
          }
        }
      } else if (mut.type === "characterData") {
        const t = (mut.target?.textContent || "").trim();
        if (t && t.length <= 240 && IDLE_REGEX.test(t)) {
          newIdleSnippet = t;
        }
      }
      if (newIdleSnippet) break;
    }

    if (newIdleSnippet && recordIdleEvent(newIdleSnippet)) {
      send("idle");
      return;
    }
    send("mutation");
  };

  const mo = new MutationObserver(handleMutations);
  const startObserver = () => {
    if (!document.body) {
      setTimeout(startObserver, 500);
      return;
    }
    const initText = (document.body.innerText || "").replace(/\s+/g, " ").trim();
    lastIdleCount = countIdleMatches(initText);
    baselineInitialized = true;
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
