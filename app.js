(() => {
  const state = {
    activeTab: "inbox",
    calls: [],
    selectedCallId: null,
    filter: "all",
    search: "",
    apiKey: localStorage.getItem("ai_call_api_key") || "",
    simCallId: null,
    simRecording: false,
    recognition: null,
    health: null,
    carrier: "gsm",
    deferredPrompt: null,
  };

  const TAB_META = {
    inbox: ["Calls Inbox", "Messages and transcripts captured while you were away"],
    simulator: ["Test Simulator", "Simulate a caller in any language without a phone number"],
    settings: ["Assistant Settings", "Customize your greeting, voice, and availability"],
    setup: ["Phone Setup", "Connect Twilio or Exotel and forward your mobile calls"],
  };

  const $ = (id) => document.getElementById(id);

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(msg) {
    const el = $("toast");
    el.textContent = msg;
    el.classList.remove("hidden");
    clearTimeout(showToast._timer);
    showToast._timer = setTimeout(() => el.classList.add("hidden"), 2600);
  }

  async function api(path, options = {}) {
    const headers = { ...(options.headers || {}) };
    if (options.body && !headers["Content-Type"]) {
      headers["Content-Type"] = "application/json";
    }
    if (state.apiKey) {
      headers["X-API-Key"] = state.apiKey;
    }
    const res = await fetch(path, { ...options, headers });
    if (res.status === 401) {
      $("authModal").classList.remove("hidden");
      throw new Error("Unauthorized");
    }
    if (!res.ok) {
      let detail = res.statusText;
      try {
        const data = await res.json();
        detail = data.detail || detail;
      } catch (_) {}
      throw new Error(detail);
    }
    return res.json();
  }

  function formatTime(iso) {
    if (!iso) return "";
    const d = new Date(iso);
    if (Number.isNaN(d.getTime())) return iso;
    return d.toLocaleString([], {
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
    });
  }

  function urgencyBadge(urgency) {
    const u = (urgency || "normal").toLowerCase();
    if (u === "urgent") return '<span class="badge badge-urgent">Urgent</span>';
    if (u === "high") return '<span class="badge badge-warn">High</span>';
    if (u === "low") return '<span class="badge badge-neutral">Low</span>';
    return '<span class="badge badge-primary">Normal</span>';
  }

  function updateModeDot(mode) {
    const dot = $("quickModeDot");
    dot.className = "mode-dot " + (mode || "unavailable");
  }

  // --- Tabs ---
  function switchTab(tab) {
    state.activeTab = tab;
    document.querySelectorAll(".nav-item").forEach((b) => {
      b.classList.toggle("active", b.dataset.tab === tab);
    });
    document.querySelectorAll(".tab-panel").forEach((p) => {
      p.classList.toggle("active", p.id === `tab-${tab}`);
    });
    const [title, sub] = TAB_META[tab] || TAB_META.inbox;
    $("pageTitle").textContent = title;
    $("pageSubtitle").textContent = sub;
    if (tab === "setup") renderSetup();
    if (tab === "inbox") refreshInbox();
  }

  // --- Health & Setup ---
  async function loadHealth() {
    try {
      const h = await fetch("/api/health").then((r) => r.json());
      state.health = h;
      const pill = $("aiStatusPill");
      if (h.gemini_configured) {
        pill.className = "status-pill ready";
        $("aiStatusText").textContent = "Gemini Live Ready";
        $("simDemoBadge").classList.add("hidden");
      } else {
        pill.className = "status-pill demo";
        $("aiStatusText").textContent = "Demo Mode (no API key)";
        $("simDemoBadge").classList.remove("hidden");
      }
      if (h.twilio_phone_number && !$("virtualNumberInput").value) {
        $("virtualNumberInput").value = h.twilio_phone_number;
      }
      if (state.activeTab === "setup") renderSetup();
    } catch (_) {
      $("aiStatusText").textContent = "Server offline";
    }
  }

  function renderSetup() {
    const w = state.health?.webhooks;
    const container = $("webhookUrls");
    if (w) {
      const rows = [
        ["Twilio Voice Webhook (POST)", w.twilio_voice],
        ["Twilio Status Callback (POST)", w.twilio_status],
        ["Twilio Media Stream (WSS)", w.twilio_ws],
        ["Exotel Voicebot Applet (WSS)", w.exotel_voicebot_ws],
      ];
      container.innerHTML = rows
        .map(
          ([label, val]) => `
        <div class="copy-row">
          <div class="copy-row-text">
            <div class="copy-row-label">${escapeHtml(label)}</div>
            <div class="copy-row-val">${escapeHtml(val)}</div>
          </div>
          <button class="btn btn-ghost" data-copy="${escapeHtml(val)}">Copy</button>
        </div>`
        )
        .join("");
    }
    renderForwardingCodes();
  }

  function renderForwardingCodes() {
    const rawNum = ($("virtualNumberInput").value || "9876543210").replace(/[^\d+]/g, "");
    const num10 = rawNum.replace(/^\+?91/, "") || rawNum;
    const codes =
      state.carrier === "jio"
        ? [
            ["Forward when unanswered (Recommended)", `*403*${num10}`],
            ["Forward when busy", `*405*${num10}`],
            ["Forward when unreachable / switched off", `*409*${num10}`],
            ["Forward ALL calls unconditionally", `*401*${num10}`],
            ["Cancel ALL Jio call forwarding", "*413"],
          ]
        : [
            ["Forward when unanswered (Recommended)", `*61*${num10}#`],
            ["Forward when busy", `*67*${num10}#`],
            ["Forward when unreachable / switched off", `*62*${num10}#`],
            ["Forward ALL calls unconditionally", `*21*${num10}#`],
            ["Check forwarding status", "*#21#"],
            ["Cancel ALL call forwarding", "##002#"],
          ];
    $("forwardingCodes").innerHTML = codes
      .map(([label, code]) => {
        const telHref = "tel:" + code.replace(/#/g, "%23");
        return `
      <div class="copy-row">
        <div class="copy-row-text">
          <div class="copy-row-label">${escapeHtml(label)}</div>
          <div class="copy-row-val">${escapeHtml(code)}</div>
        </div>
        <div class="row-actions">
          <a class="btn btn-primary" href="${escapeHtml(telHref)}">Dial</a>
          <button class="btn btn-ghost" data-copy="${escapeHtml(code)}">Copy</button>
        </div>
      </div>`;
      })
      .join("");
  }

  // --- Settings ---
  async function loadSettings() {
    const s = await api("/api/settings");
    $("sidebarAssistantName").textContent = s.assistant_name || "Aria";
    $("quickModeSelect").value = s.availability_mode || "unavailable";
    updateModeDot(s.availability_mode);

    $("setOwnerName").value = s.owner_name || "";
    $("setAssistantName").value = s.assistant_name || "";
    $("setMode").value = s.availability_mode || "unavailable";
    $("setVoice").value = s.voice_name || "Aoede";
    $("setAwayReason").value = s.away_reason || "";
    $("setReturnTime").value = s.return_time || "";
    $("setMaxSeconds").value = s.max_call_seconds || 180;
    $("setGreetingHint").value = s.greeting_hint || "";
    $("setOwnerPhone").value = s.owner_phone_number || "";
    $("setForwardWhenAvail").checked = Boolean(s.forward_when_available);
  }

  async function saveSettingsPayload(payload) {
    const updated = await api("/api/settings", {
      method: "PUT",
      body: JSON.stringify(payload),
    });
    $("sidebarAssistantName").textContent = updated.assistant_name || "Aria";
    $("quickModeSelect").value = updated.availability_mode || "unavailable";
    $("setMode").value = updated.availability_mode || "unavailable";
    updateModeDot(updated.availability_mode);
    return updated;
  }

  // --- Inbox ---
  async function refreshInbox() {
    try {
      const [stats, data] = await Promise.all([
        api("/api/stats"),
        api(buildCallsQuery()),
      ]);
      $("statTotal").textContent = stats.total_calls;
      $("statUnread").textContent = stats.unread_calls;
      $("statUrgent").textContent = stats.urgent_calls;
      $("statToday").textContent = stats.today_calls;

      const badge = $("unreadBadge");
      if (stats.unread_calls > 0) {
        badge.textContent = stats.unread_calls;
        badge.classList.remove("hidden");
      } else {
        badge.classList.add("hidden");
      }

      state.calls = data.calls || [];
      renderCallsList();
      if (state.selectedCallId) {
        const stillExists = state.calls.some((c) => c.id === state.selectedCallId);
        if (!stillExists) {
          state.selectedCallId = null;
          renderEmptyDetail();
        }
      }
    } catch (err) {
      if (err.message !== "Unauthorized") console.error(err);
    }
  }

  function buildCallsQuery() {
    const params = new URLSearchParams();
    if (state.search.trim()) params.set("search", state.search.trim());
    if (state.filter === "unread") params.set("unread_only", "true");
    if (state.filter === "urgent") params.set("urgency", "urgent,high");
    const qs = params.toString();
    return `/api/calls${qs ? "?" + qs : ""}`;
  }

  function renderCallsList() {
    const el = $("callsList");
    if (!state.calls.length) {
      el.innerHTML = `<div class="empty-state">No calls match your filter. Try the <strong>Test Simulator</strong> tab to run a sample call!</div>`;
      return;
    }
    el.innerHTML = state.calls
      .map((c) => {
        const title = c.caller_name || c.caller_number || "Unknown Caller";
        const preview = c.message_summary || c.reason || "No summary recorded yet.";
        const selected = c.id === state.selectedCallId ? "selected" : "";
        const unread = !c.is_read ? "unread" : "";
        return `
        <div class="call-item ${selected} ${unread}" data-call-id="${c.id}">
          <div class="call-item-top">
            <div class="call-item-title">
              ${!c.is_read ? '<span class="unread-dot"></span>' : ""}
              <span>${escapeHtml(title)}</span>
            </div>
            <span class="call-item-time">${escapeHtml(formatTime(c.started_at))}</span>
          </div>
          <div class="call-item-preview">${escapeHtml(preview)}</div>
          <div class="call-item-tags">
            ${urgencyBadge(c.urgency)}
            ${c.detected_language && c.detected_language !== "Auto-detect" ? `<span class="badge badge-lang">${escapeHtml(c.detected_language)}</span>` : ""}
            <span class="badge badge-neutral">${escapeHtml(c.provider)}</span>
          </div>
        </div>`;
      })
      .join("");
  }

  function renderEmptyDetail() {
    $("detailPane").innerHTML = `<div class="empty-state center"><p>Select a call to view the AI summary and full transcript.</p></div>`;
  }

  async function selectCall(callId) {
    state.selectedCallId = callId;
    renderCallsList();
    try {
      const call = await api(`/api/calls/${callId}`);
      renderCallDetail(call);
    } catch (err) {
      showToast("Failed to load call: " + err.message);
    }
  }

  function renderCallDetail(call) {
    const title = call.caller_name || call.caller_number || "Unknown Caller";
    const transcriptHtml = (call.transcript || []).length
      ? call.transcript
          .map(
            (t) => `
          <div class="bubble ${escapeHtml(t.role)}">
            <span class="bubble-role">${t.role === "caller" ? "Caller" : "Assistant"}</span>
            ${escapeHtml(t.text)}
          </div>`
          )
          .join("")
      : '<p class="muted small">No transcript recorded.</p>';

    $("detailPane").innerHTML = `
      <div class="detail-header">
        <div>
          <h2>${escapeHtml(title)}</h2>
          <p class="muted small">${escapeHtml(call.caller_number)} · ${escapeHtml(formatTime(call.started_at))}</p>
        </div>
        <div class="detail-actions">
          <button class="btn btn-ghost" id="toggleReadBtn">${call.is_read ? "Mark Unread" : "Mark Read"}</button>
          <button class="btn btn-danger" id="deleteCallBtn">Delete</button>
        </div>
      </div>

      <div class="meta-grid">
        <div class="meta-box">
          <label>Urgency</label>
          <div>${urgencyBadge(call.urgency)}</div>
        </div>
        <div class="meta-box">
          <label>Language</label>
          <div><strong>${escapeHtml(call.detected_language || "Auto-detect")}</strong></div>
        </div>
        <div class="meta-box">
          <label>Callback Time</label>
          <div>${escapeHtml(call.callback_time || "Not specified")}</div>
        </div>
        <div class="meta-box">
          <label>Duration</label>
          <div>${escapeHtml(call.duration_seconds || 0)}s · ${escapeHtml(call.provider)}</div>
        </div>
      </div>

      <div class="summary-box">
        <h4>AI Message Summary</h4>
        <p style="font-weight:600;margin-bottom:4px;">${escapeHtml(call.reason || "Incoming call")}</p>
        <p>${escapeHtml(call.message_summary || "Summary will appear once the call completes.")}</p>
      </div>

      <div>
        <h4 style="margin-bottom:10px;font-size:13px;color:var(--muted);text-transform:uppercase;letter-spacing:0.04em;">Transcript</h4>
        <div class="transcript-box">${transcriptHtml}</div>
      </div>

      <div class="notes-area">
        <label for="callNotesInput" style="font-size:12.5px;font-weight:600;">Personal Notes</label>
        <textarea id="callNotesInput" class="input" rows="2" placeholder="Add follow-up notes...">${escapeHtml(call.notes || "")}</textarea>
        <div>
          <button class="btn btn-primary" id="saveNotesBtn">Save Notes</button>
        </div>
      </div>
    `;

    $("toggleReadBtn").onclick = async () => {
      const updated = await api(`/api/calls/${call.id}`, {
        method: "PATCH",
        body: JSON.stringify({ is_read: !call.is_read }),
      });
      renderCallDetail(updated);
      refreshInbox();
    };

    $("saveNotesBtn").onclick = async () => {
      const updated = await api(`/api/calls/${call.id}`, {
        method: "PATCH",
        body: JSON.stringify({ notes: $("callNotesInput").value }),
      });
      renderCallDetail(updated);
      showToast("Notes saved");
    };

    $("deleteCallBtn").onclick = async () => {
      if (!confirm("Delete this call record and transcript?")) return;
      await api(`/api/calls/${call.id}`, { method: "DELETE" });
      state.selectedCallId = null;
      renderEmptyDetail();
      refreshInbox();
      showToast("Call deleted");
    };
  }

  // --- Simulator ---
  function speakText(text) {
    if (!$("simAutoSpeak").checked || !("speechSynthesis" in window)) return;
    window.speechSynthesis.cancel();
    const utter = new SpeechSynthesisUtterance(text);
    window.speechSynthesis.speak(utter);
  }

  function appendSimBubble(role, text) {
    const win = $("simChatWindow");
    if (win.querySelector(".empty-state")) win.innerHTML = "";
    const div = document.createElement("div");
    div.className = `bubble ${role}`;
    div.innerHTML = `<span class="bubble-role">${role === "caller" ? "Caller" : "Assistant"}</span>${escapeHtml(text)}`;
    win.appendChild(div);
    win.scrollTop = win.scrollHeight;
  }

  function renderSimSummary(call) {
    const el = $("simSummaryPreview");
    if (!call || (!call.message_summary && !call.reason)) {
      el.innerHTML = `<p class="muted small">Listening... share your name and reason for calling.</p>`;
      return;
    }
    el.innerHTML = `
      <h4>Saved Message</h4>
      <p style="margin-bottom:6px;">${urgencyBadge(call.urgency)} <span class="badge badge-lang">${escapeHtml(call.detected_language || "Auto-detect")}</span></p>
      <p><strong>Caller:</strong> ${escapeHtml(call.caller_name || "Unknown")}</p>
      <p><strong>Reason:</strong> ${escapeHtml(call.reason || "-")}</p>
      <p style="margin-top:6px;">${escapeHtml(call.message_summary || "-")}</p>
      ${call.callback_time ? `<p style="margin-top:6px;"><strong>Callback:</strong> ${escapeHtml(call.callback_time)}</p>` : ""}
    `;
  }

  function setSimActive(active) {
    $("simStartBtn").classList.toggle("hidden", active);
    $("simEndBtn").classList.toggle("hidden", !active);
    $("simInput").disabled = !active;
    $("simSendBtn").disabled = !active;
    $("simInput").placeholder = active
      ? "Type or speak as the caller in any language..."
      : "Start a call first, then speak or type as the caller...";
  }

  async function startSimulator() {
    try {
      const res = await api("/api/simulator/start", {
        method: "POST",
        body: JSON.stringify({
          caller_number: $("simCallerNumber").value || "+919800000000",
        }),
      });
      state.simCallId = res.call_id;
      $("simChatWindow").innerHTML = "";
      $("simLangBadge").textContent = "Language: Auto-detect";
      $("simDemoBadge").classList.toggle("hidden", !res.demo_mode);
      setSimActive(true);
      appendSimBubble("assistant", res.greeting);
      renderSimSummary(res.call);
      speakText(res.greeting);
      $("simInput").focus();
    } catch (err) {
      showToast("Could not start simulator: " + err.message);
    }
  }

  async function sendSimMessage(message) {
    if (!state.simCallId || !message.trim()) return;
    appendSimBubble("caller", message);
    $("simInput").value = "";
    $("simSendBtn").disabled = true;
    try {
      const res = await api(`/api/simulator/${state.simCallId}/turn`, {
        method: "POST",
        body: JSON.stringify({ message }),
      });
      appendSimBubble("assistant", res.reply);
      speakText(res.reply);
      if (res.detected_language) {
        $("simLangBadge").textContent = `Language: ${res.detected_language}`;
      }
      renderSimSummary(res.call);
      if (res.message_saved) showToast("Message saved to Calls Inbox");
      if (res.call_ended) {
        setSimActive(false);
        state.simCallId = null;
        showToast("Call ended and saved");
        refreshInbox();
      }
    } catch (err) {
      showToast("Simulator error: " + err.message);
    } finally {
      if (state.simCallId) $("simSendBtn").disabled = false;
    }
  }

  async function endSimulator() {
    if (!state.simCallId) return;
    try {
      const call = await api(`/api/simulator/${state.simCallId}/end`, { method: "POST" });
      renderSimSummary(call);
      showToast("Call ended & saved to Inbox");
    } catch (err) {
      showToast("Error ending call: " + err.message);
    } finally {
      state.simCallId = null;
      setSimActive(false);
      refreshInbox();
    }
  }

  function setupSpeechMic() {
    const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;
    const btn = $("simMicBtn");
    if (!SpeechRec) {
      btn.title = "Speech recognition not supported in this browser";
      btn.disabled = true;
      return;
    }
    const rec = new SpeechRec();
    rec.interimResults = false;
    rec.maxAlternatives = 1;
    rec.onresult = (e) => {
      const text = e.results?.[0]?.[0]?.transcript || "";
      if (text) {
        $("simInput").value = text;
        if (state.simCallId) sendSimMessage(text);
      }
    };
    rec.onend = () => {
      state.simRecording = false;
      btn.classList.remove("recording");
    };
    rec.onerror = () => {
      state.simRecording = false;
      btn.classList.remove("recording");
    };
    btn.addEventListener("click", () => {
      if (!state.simCallId) {
        showToast("Click Start Call first");
        return;
      }
      if (state.simRecording) {
        rec.stop();
      } else {
        state.simRecording = true;
        btn.classList.add("recording");
        rec.start();
      }
    });
  }

  // --- Events ---
  function bindEvents() {
    document.querySelectorAll(".nav-item").forEach((btn) => {
      btn.addEventListener("click", () => switchTab(btn.dataset.tab));
    });

    $("refreshBtn").addEventListener("click", () => {
      refreshInbox();
      loadHealth();
    });

    $("quickModeSelect").addEventListener("change", async (e) => {
      try {
        await saveSettingsPayload({ availability_mode: e.target.value });
        showToast(`Status set to ${e.target.value}`);
      } catch (err) {
        showToast("Failed to update status: " + err.message);
      }
    });

    let searchTimer;
    $("searchInput").addEventListener("input", (e) => {
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        state.search = e.target.value;
        refreshInbox();
      }, 220);
    });

    document.querySelectorAll(".filter-chips .chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        document.querySelectorAll(".filter-chips .chip").forEach((c) => c.classList.remove("active"));
        chip.classList.add("active");
        state.filter = chip.dataset.filter;
        refreshInbox();
      });
    });

    $("callsList").addEventListener("click", (e) => {
      const item = e.target.closest(".call-item");
      if (item) selectCall(Number(item.dataset.callId));
    });

    $("simStartBtn").addEventListener("click", startSimulator);
    $("simEndBtn").addEventListener("click", endSimulator);
    $("simForm").addEventListener("submit", (e) => {
      e.preventDefault();
      sendSimMessage($("simInput").value);
    });

    document.querySelectorAll("[data-sample]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        if (!state.simCallId) await startSimulator();
        sendSimMessage(btn.dataset.sample);
      });
    });

    $("settingsForm").addEventListener("submit", async (e) => {
      e.preventDefault();
      try {
        await saveSettingsPayload({
          owner_name: $("setOwnerName").value,
          assistant_name: $("setAssistantName").value,
          availability_mode: $("setMode").value,
          voice_name: $("setVoice").value,
          away_reason: $("setAwayReason").value,
          return_time: $("setReturnTime").value,
          max_call_seconds: Number($("setMaxSeconds").value),
          greeting_hint: $("setGreetingHint").value,
          owner_phone_number: $("setOwnerPhone").value,
          forward_when_available: $("setForwardWhenAvail").checked,
        });
        $("settingsSaveMsg").textContent = "Saved!";
        setTimeout(() => ($("settingsSaveMsg").textContent = ""), 2500);
        showToast("Assistant settings saved");
      } catch (err) {
        showToast("Save failed: " + err.message);
      }
    });

    $("virtualNumberInput").addEventListener("input", renderForwardingCodes);

    document.querySelectorAll("#carrierChips .chip").forEach((chip) => {
      chip.addEventListener("click", () => {
        document.querySelectorAll("#carrierChips .chip").forEach((c) => c.classList.remove("active"));
        chip.classList.add("active");
        state.carrier = chip.dataset.carrier;
        renderForwardingCodes();
      });
    });

    window.addEventListener("beforeinstallprompt", (e) => {
      e.preventDefault();
      state.deferredPrompt = e;
      $("installAppBtn").classList.remove("hidden");
    });

    $("installAppBtn").addEventListener("click", async () => {
      if (!state.deferredPrompt) return;
      state.deferredPrompt.prompt();
      await state.deferredPrompt.userChoice;
      state.deferredPrompt = null;
      $("installAppBtn").classList.add("hidden");
    });

    window.addEventListener("appinstalled", () => {
      $("installAppBtn").classList.add("hidden");
      showToast("Installed on your home screen!");
    });

    document.body.addEventListener("click", async (e) => {
      const copyBtn = e.target.closest("[data-copy]");
      if (copyBtn) {
        try {
          await navigator.clipboard.writeText(copyBtn.dataset.copy);
          showToast("Copied to clipboard");
        } catch (_) {
          showToast("Copy failed");
        }
      }
    });

    $("authSaveBtn").addEventListener("click", async () => {
      state.apiKey = $("authKeyInput").value.trim();
      localStorage.setItem("ai_call_api_key", state.apiKey);
      $("authModal").classList.add("hidden");
      await Promise.all([loadSettings(), refreshInbox()]);
    });

    setupSpeechMic();
  }

  async function init() {
    if ("serviceWorker" in navigator) {
      navigator.serviceWorker.register("/sw.js").catch(() => {});
    }
    bindEvents();
    await loadHealth();
    try {
      await Promise.all([loadSettings(), refreshInbox()]);
    } catch (_) {}
    // Keep inbox fresh while open
    setInterval(() => {
      if (state.activeTab === "inbox" && !document.hidden) {
        refreshInbox();
      }
    }, 8000);
  }

  init();
})();
