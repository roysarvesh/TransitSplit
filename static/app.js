(() => {
  const ZERO_DECIMAL = new Set([
    "bif", "clp", "djf", "gnf", "jpy", "kmf", "krw",
    "mga", "pyg", "rwf", "ugx", "vnd", "vuv", "xaf", "xof", "xpf"
  ]);

  const CURRENCY_NOTES = {
    usd: "USD settles in cents (2 decimals). Dynamic payment methods adapt to each buyer's locale.",
    eur: "EUR supports SEPA/card methods depending on your Stripe Dashboard payment method settings.",
    gbp: "GBP settles in pence (2 decimals). Ideal for UK & Eurostar group bookings.",
    jpy: "JPY is a zero-decimal currency — enter whole yen amounts (no decimal places).",
    sgd: "SGD settles in cents (2 decimals). Supports cards and regional wallets enabled on Stripe.",
    aud: "AUD settles in cents (2 decimals). Cross-border FX conversion is handled by Stripe Checkout.",
    cad: "CAD settles in cents (2 decimals). Ensure total per share meets Stripe's minimum charge."
  };

  const MODE_COPY = {
    checkout: "Creates a dedicated one-time Stripe Checkout Session per participant with exact share metadata.",
    link: "Creates a reusable Stripe Price + Payment Link per participant — easy to paste into group chats."
  };

  const PRESETS = {
    usd3: {
      title: "Tokyo Group Rail & Tour Pass",
      totalamount: "100.00",
      currency: "usd",
      mode: "checkout",
      members: [
        { name: "Alice", weight: 1 },
        { name: "Bob", weight: 1 },
        { name: "Charlie", weight: 1 }
      ]
    },
    gbp4: {
      title: "London & Eurostar Group Pass",
      totalamount: "260.00",
      currency: "gbp",
      mode: "link",
      members: [
        { name: "Maya", weight: 1 },
        { name: "Liam", weight: 1 },
        { name: "Noah", weight: 1 },
        { name: "Sofia", weight: 1 }
      ]
    },
    jpy3: {
      title: "Shinkansen Reserved Car",
      totalamount: "30000",
      currency: "jpy",
      mode: "checkout",
      members: [
        { name: "Kenji", weight: 2 },
        { name: "Hana", weight: 1 },
        { name: "Leo", weight: 1 }
      ]
    }
  };

  // DOM Elements
  const themeToggle = document.getElementById("themeToggle");
  const healthDot = document.getElementById("healthDot");
  const healthText = document.getElementById("healthText");
  const splitForm = document.getElementById("splitForm");
  const titleInput = document.getElementById("title");
  const amountInput = document.getElementById("totalamount");
  const currencySelect = document.getElementById("currency");
  const deadlineSelect = document.getElementById("deadlineMinutes");
  const modeInputs = document.querySelectorAll('input[name="mode"]');
  const modeMicrocopy = document.getElementById("modeMicrocopy");
  const guardrailNote = document.getElementById("guardrailNote");
  const includeEmailsToggle = document.getElementById("includeEmailsToggle");
  const customWeightsToggle = document.getElementById("customWeightsToggle");
  const participantList = document.getElementById("participantList");
  const addParticipantBtn = document.getElementById("addParticipantBtn");
  const previewTotalMinor = document.getElementById("previewTotalMinor");
  const previewSumCheck = document.getElementById("previewSumCheck");
  const formError = document.getElementById("formError");
  const submitBtn = document.getElementById("submitBtn");
  const submitSpinner = document.getElementById("submitSpinner");
  const submitLabel = document.getElementById("submitLabel");

  const trackerError = document.getElementById("trackerError");
  const trackerEmpty = document.getElementById("trackerEmpty");
  const trackerContent = document.getElementById("trackerContent");
  const bookingTitleEl = document.getElementById("bookingTitle");
  const bookingIdEl = document.getElementById("bookingIdText");
  const bookingTotalEl = document.getElementById("bookingTotal");
  const bookingModeEl = document.getElementById("bookingMode");
  const deadlineCountdownEl = document.getElementById("deadlineCountdown");
  const lockPill = document.getElementById("lockPill");
  const progressLabel = document.getElementById("progressLabel");
  const pollLabel = document.getElementById("pollLabel");
  const progressTrack = document.getElementById("progressTrack");
  const progressFill = document.getElementById("progressFill");
  const refreshNowBtn = document.getElementById("refreshNowBtn");
  const shareList = document.getElementById("shareList");
  const activityList = document.getElementById("activityList");
  const liveAnnouncer = document.getElementById("liveAnnouncer");

  // State
  let participants = [
    { name: "Alice", email: "", weight: 1 },
    { name: "Bob", email: "", weight: 1 },
    { name: "Charlie", email: "", weight: 1 }
  ];
  let activeBookingId = null;
  let activeExpiresAt = null;
  let pollTimer = null;
  let countdownTimer = null;
  let previousShareStatuses = {};
  let previousLocked = null;

  // Theme Initialization
  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    themeToggle.textContent = theme === "dark" ? "Light Mode" : "Dark Mode";
    themeToggle.setAttribute("aria-pressed", String(theme === "dark"));
  }

  const savedTheme = localStorage.getItem("transitsplit_theme");
  const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
  applyTheme(savedTheme || (prefersDark ? "dark" : "light"));

  themeToggle.addEventListener("click", () => {
    const current = document.documentElement.getAttribute("data-theme") === "dark" ? "dark" : "light";
    const next = current === "dark" ? "light" : "dark";
    localStorage.setItem("transitsplit_theme", next);
    applyTheme(next);
  });

  // Formatting & Exact Integer Splitting
  function toMinorUnits(amountStr, currency) {
    const num = Number(amountStr);
    if (!Number.isFinite(num) || num <= 0) return 0;
    const mult = ZERO_DECIMAL.has(currency.toLowerCase()) ? 1 : 100;
    return Math.round(num * mult);
  }

  function formatMinorUnits(minor, currency) {
    const cur = currency.toUpperCase();
    if (ZERO_DECIMAL.has(currency.toLowerCase())) {
      return `${minor.toLocaleString()} ${cur}`;
    }
    return `${(minor / 100).toFixed(2)} ${cur}`;
  }

  function computeExactShares(totalMinor, weights) {
    if (totalMinor <= 0 || weights.length === 0) return weights.map(() => 0);
    const safeWeights = weights.map((w) => (Number.isFinite(w) && w > 0 ? w : 0));
    const totalWeight = safeWeights.reduce((acc, w) => acc + w, 0);
    if (totalWeight <= 0) return weights.map(() => 0);

    const exact = safeWeights.map((w) => (totalMinor * w) / totalWeight);
    const floors = exact.map((val) => Math.floor(val));
    const remainder = totalMinor - floors.reduce((a, b) => a + b, 0);

    const ranked = exact
      .map((val, idx) => ({ idx, frac: val - floors[idx] }))
      .sort((a, b) => (b.frac - a.frac) || (a.idx - b.idx));

    for (let i = 0; i < remainder; i += 1) {
      floors[ranked[i].idx] += 1;
    }
    return floors;
  }

  function selectedMode() {
    const checked = document.querySelector('input[name="mode"]:checked');
    return checked ? checked.value : "checkout";
  }

  function updateCurrencyAndModeUI() {
    const cur = currencySelect.value.toLowerCase();
    guardrailNote.textContent = CURRENCY_NOTES[cur] || "";
    amountInput.step = ZERO_DECIMAL.has(cur) ? "1" : "0.01";
    modeMicrocopy.textContent = MODE_COPY[selectedMode()] || "";
    updatePreview();
  }

  function updatePreview() {
    const cur = currencySelect.value.toLowerCase();
    const totalMinor = toMinorUnits(amountInput.value, cur);
    const useWeights = customWeightsToggle.checked;
    const weights = participants.map((p) => (useWeights ? Number(p.weight) : 1));
    const shares = computeExactShares(totalMinor, weights);

    const chips = participantList.querySelectorAll(".share-preview-chip");
    chips.forEach((chip, idx) => {
      chip.textContent = formatMinorUnits(shares[idx] || 0, cur);
    });

    const unitLabel = ZERO_DECIMAL.has(cur) ? cur.toUpperCase() : "cents";
    previewTotalMinor.textContent = `${totalMinor.toLocaleString()} ${unitLabel}`;
    const sum = shares.reduce((a, b) => a + b, 0);
    previewSumCheck.textContent = totalMinor > 0 && sum === totalMinor
      ? `Exact sum: ${formatMinorUnits(sum, cur)} (0 lost)`
      : "Enter a positive amount & valid weights";
  }

  function renderParticipants() {
    const useWeights = customWeightsToggle.checked;
    const useEmails = includeEmailsToggle && includeEmailsToggle.checked;
    participantList.innerHTML = "";

    participants.forEach((member, idx) => {
      const row = document.createElement("div");
      row.className = `participant-row${useWeights ? " with-weight" : ""}`;
      if (useEmails) {
        row.style.gridTemplateColumns = useWeights ? "1fr 1.1fr 84px auto auto" : "1fr 1.1fr auto auto";
      }

      const nameInput = document.createElement("input");
      nameInput.type = "text";
      nameInput.placeholder = `Member ${idx + 1}`;
      nameInput.value = member.name;
      nameInput.required = true;
      nameInput.setAttribute("aria-label", `Participant ${idx + 1} name`);
      nameInput.addEventListener("input", (e) => {
        participants[idx].name = e.target.value;
      });
      row.appendChild(nameInput);

      if (useEmails) {
        const emailInput = document.createElement("input");
        emailInput.type = "email";
        emailInput.placeholder = "email@example.com (optional)";
        emailInput.value = member.email || "";
        emailInput.setAttribute("aria-label", `Participant ${idx + 1} email`);
        emailInput.addEventListener("input", (e) => {
          participants[idx].email = e.target.value;
        });
        row.appendChild(emailInput);
      }

      if (useWeights) {
        const weightInput = document.createElement("input");
        weightInput.type = "number";
        weightInput.min = "0.1";
        weightInput.step = "0.1";
        weightInput.value = member.weight;
        weightInput.setAttribute("aria-label", `Participant ${idx + 1} weight`);
        weightInput.addEventListener("input", (e) => {
          participants[idx].weight = parseFloat(e.target.value) || 0;
          updatePreview();
        });
        row.appendChild(weightInput);
      }

      const chip = document.createElement("span");
      chip.className = "share-preview-chip tabular";
      chip.textContent = "0.00";
      row.appendChild(chip);

      const removeBtn = document.createElement("button");
      removeBtn.type = "button";
      removeBtn.className = "btn btn-icon";
      removeBtn.textContent = "✕";
      removeBtn.disabled = participants.length <= 1;
      removeBtn.setAttribute("aria-label", `Remove participant ${idx + 1}`);
      removeBtn.addEventListener("click", () => {
        if (participants.length > 1) {
          participants.splice(idx, 1);
          renderParticipants();
        }
      });
      row.appendChild(removeBtn);

      participantList.appendChild(row);
    });

    updatePreview();
  }

  function showFormError(message) {
    formError.textContent = message;
    formError.classList.remove("hidden");
  }

  function clearFormError() {
    formError.textContent = "";
    formError.classList.add("hidden");
  }

  function showTrackerError(message) {
    if (!trackerError) {
      showFormError(message);
      return;
    }
    trackerError.textContent = message;
    trackerError.classList.remove("hidden");
  }

  function clearTrackerError() {
    if (!trackerError) return;
    trackerError.textContent = "";
    trackerError.classList.add("hidden");
  }

  function appendActivity(message) {
    const li = document.createElement("li");
    li.className = "activity-item";
    const msgSpan = document.createElement("span");
    msgSpan.textContent = message;
    const timeSpan = document.createElement("span");
    timeSpan.className = "activity-time tabular";
    timeSpan.textContent = new Date().toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit" });
    li.appendChild(msgSpan);
    li.appendChild(timeSpan);
    activityList.prepend(li);
  }

  function announce(message) {
    liveAnnouncer.textContent = message;
  }

  function renderBooking(booking) {
    clearTrackerError();
    trackerEmpty.classList.add("hidden");
    trackerContent.classList.remove("hidden");

    bookingTitleEl.textContent = booking.title;
    bookingIdEl.textContent = booking.bookingid;
    bookingTotalEl.textContent = booking.totalamount;
    bookingModeEl.textContent = booking.mode === "checkout" ? "Checkout Session" : "Payment Link";
    activeExpiresAt = booking.expiresat || null;
    updateCountdownDisplay(booking.locked);

    const pct = booking.totalshares > 0
      ? Math.round((booking.paidcount / booking.totalshares) * 100)
      : 0;
    progressLabel.textContent = `${booking.paidcount} / ${booking.totalshares} shares paid`;
    progressFill.style.width = `${pct}%`;
    progressFill.classList.toggle("complete", Boolean(booking.locked));
    if (progressTrack) progressTrack.setAttribute("aria-valuenow", String(pct));

    if (booking.locked) {
      lockPill.className = "status-pill pill-paid";
      lockPill.textContent = "LOCKED — ALL SHARES PAID";
      pollLabel.textContent = "Settlement complete";
      stopPolling();
    } else if (booking.expired) {
      lockPill.className = "status-pill pill-failed";
      lockPill.textContent = "EXPIRED — DEADLINE PASSED";
      pollLabel.textContent = "Booking deadline passed";
      stopPolling();
    } else if (booking.failedcount > 0) {
      lockPill.className = "status-pill pill-failed";
      lockPill.textContent = "ACTION REQUIRED — FAILED SHARE";
    } else {
      lockPill.className = "status-pill pill-pending";
      lockPill.textContent = "OPEN — AWAITING SHARES";
    }

    // Track transitions for activity log & screen-reader announcements
    for (const share of booking.shares) {
      const prev = previousShareStatuses[share.shareid];
      if (prev && prev !== share.status) {
        const msg = `${share.name} (${share.amountformatted}) transitioned ${prev} -> ${share.status}`;
        appendActivity(msg);
        announce(msg);
      }
      previousShareStatuses[share.shareid] = share.status;
    }

    if (previousLocked === false && booking.locked === true) {
      const lockMsg = `Booking ${booking.bookingid} locked — all ${booking.totalshares} shares paid.`;
      appendActivity(lockMsg);
      announce(lockMsg);
    }
    previousLocked = booking.locked;

    shareList.innerHTML = "";
    for (const share of booking.shares) {
      const card = document.createElement("div");
      card.className = "share-card";

      const main = document.createElement("div");
      main.className = "share-main";

      const nameEl = document.createElement("span");
      nameEl.className = "share-name";
      nameEl.textContent = `${share.name} — ${share.amountformatted}`;

      const subEl = document.createElement("span");
      subEl.className = "share-sub mono";
      const attemptsSuffix = share.attempts && share.attempts > 1 ? ` • Attempt #${share.attempts}` : "";
      subEl.textContent = `${share.shareid}${attemptsSuffix}`;

      main.appendChild(nameEl);
      main.appendChild(subEl);

      const actions = document.createElement("div");
      actions.className = "share-actions";

      const badge = document.createElement("span");
      badge.className = `status-pill ${
        share.status === "paid"
          ? "pill-paid"
          : (share.status === "failed" || share.status === "expired")
            ? "pill-failed"
            : "pill-pending"
      }`;
      badge.textContent = share.status;

      const copyBtn = document.createElement("button");
      copyBtn.type = "button";
      copyBtn.className = "btn btn-secondary";
      copyBtn.textContent = "Copy Link";
      copyBtn.addEventListener("click", async () => {
        try {
          await navigator.clipboard.writeText(share.paymenturl);
          copyBtn.textContent = "Copied!";
          setTimeout(() => { copyBtn.textContent = "Copy Link"; }, 1500);
        } catch {
          window.prompt("Copy payment link:", share.paymenturl);
        }
      });

      const openBtn = document.createElement("a");
      openBtn.className = "btn btn-checkout";
      openBtn.href = share.paymenturl;
      openBtn.target = "_blank";
      openBtn.rel = "noopener noreferrer";
      openBtn.textContent = "Open payment link";

      actions.appendChild(badge);
      if (share.status !== "paid" && !booking.locked && !booking.expired) {
        const reissueBtn = document.createElement("button");
        reissueBtn.type = "button";
        reissueBtn.className = "btn btn-reissue";
        reissueBtn.textContent = (share.status === "failed" || share.status === "expired")
          ? "Retry / Re-issue"
          : "Re-issue Link";
        reissueBtn.addEventListener("click", async () => {
          clearTrackerError();
          reissueBtn.disabled = true;
          reissueBtn.textContent = "Re-issuing...";
          try {
            const resp = await fetch(
              `/api/shares/${encodeURIComponent(share.shareid)}/reissue`,
              { method: "POST" }
            );
            const updated = await resp.json();
            if (!resp.ok) throw new Error(updated.error || "Failed to re-issue link");
            appendActivity(`Re-issued payment link for ${share.name} (${share.shareid}).`);
            renderBooking(updated);
          } catch (err) {
            showTrackerError(err.message);
            reissueBtn.disabled = false;
            reissueBtn.textContent = "Retry / Re-issue";
          }
        });
        actions.appendChild(reissueBtn);
      }
      actions.appendChild(copyBtn);
      actions.appendChild(openBtn);

      card.appendChild(main);
      card.appendChild(actions);
      shareList.appendChild(card);
    }
  }

  async function fetchBooking(bookingId, sync = false) {
    const query = sync ? "?sync=1" : "";
    const resp = await fetch(`/api/bookings/${encodeURIComponent(bookingId)}${query}`);
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || "Failed to load booking");
    renderBooking(data);
  }

  function stopPolling() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function startPolling(bookingId) {
    stopPolling();
    activeBookingId = bookingId;
    pollLabel.textContent = "Auto-polling every 3s";
    pollTimer = setInterval(() => {
      if (activeBookingId) {
        fetchBooking(activeBookingId).catch(() => {});
      }
    }, 3000);
  }

  // Event Listeners
  document.querySelectorAll(".preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => {
      const preset = PRESETS[btn.dataset.preset];
      if (!preset) return;
      titleInput.value = preset.title;
      amountInput.value = preset.totalamount;
      currencySelect.value = preset.currency;
      const modeRadio = document.querySelector(`input[name="mode"][value="${preset.mode}"]`);
      if (modeRadio) modeRadio.checked = true;
      participants = preset.members.map((m) => ({ ...m }));
      const hasCustom = participants.some((m) => m.weight !== participants[0].weight);
      customWeightsToggle.checked = hasCustom;
      clearFormError();
      updateCurrencyAndModeUI();
      renderParticipants();
    });
  });

  amountInput.addEventListener("input", updatePreview);
  currencySelect.addEventListener("change", updateCurrencyAndModeUI);
  modeInputs.forEach((input) => input.addEventListener("change", updateCurrencyAndModeUI));
  if (includeEmailsToggle) includeEmailsToggle.addEventListener("change", renderParticipants);
  customWeightsToggle.addEventListener("change", renderParticipants);

  addParticipantBtn.addEventListener("click", () => {
    participants.push({ name: `Member ${participants.length + 1}`, email: "", weight: 1 });
    renderParticipants();
  });

  refreshNowBtn.addEventListener("click", () => {
    if (!activeBookingId) return;
    clearTrackerError();
    fetchBooking(activeBookingId, true)
      .then(() => appendActivity("Synced latest status with Stripe."))
      .catch((err) => showTrackerError(err.message));
  });

  splitForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    clearFormError();

    const cleanedMembers = participants
      .map((m) => ({
        name: m.name.trim(),
        email: includeEmailsToggle && includeEmailsToggle.checked ? (m.email || "").trim() : "",
        weight: customWeightsToggle.checked ? Number(m.weight) : 1
      }))
      .filter((m) => m.name.length > 0);

    if (cleanedMembers.length === 0) {
      showFormError("Please add at least one participant with a name.");
      return;
    }

    if (customWeightsToggle.checked && cleanedMembers.some((m) => !Number.isFinite(m.weight) || m.weight <= 0)) {
      showFormError("All custom weights must be positive numbers.");
      return;
    }

    submitBtn.disabled = true;
    submitSpinner.classList.remove("hidden");
    submitLabel.textContent = "Creating Stripe Shares...";

    try {
      const resp = await fetch("/api/splits", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: titleInput.value.trim(),
          totalamount: amountInput.value,
          currency: currencySelect.value,
          mode: selectedMode(),
          deadline_minutes: Number(deadlineSelect.value),
          members: cleanedMembers
        })
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Unable to create split");

      previousShareStatuses = {};
      previousLocked = false;
      activityList.innerHTML = "";
      appendActivity(`Created booking ${data.bookingid} (${data.totalshares} shares via ${data.mode}).`);
      renderBooking(data);
      startPolling(data.bookingid);

      const url = new URL(window.location.href);
      url.searchParams.set("booking_id", data.bookingid);
      window.history.replaceState({}, "", url);
    } catch (err) {
      showFormError(err.message);
    } finally {
      submitBtn.disabled = false;
      submitSpinner.classList.add("hidden");
      submitLabel.textContent = "Generate Group Payment Links";
    }
  });

  function updateCountdownDisplay(isLocked = false) {
    if (isLocked) {
      deadlineCountdownEl.textContent = "Settled";
      return;
    }
    if (!activeExpiresAt) {
      deadlineCountdownEl.textContent = "--:--";
      return;
    }
    const msLeft = Date.parse(activeExpiresAt) - Date.now();
    if (msLeft <= 0) {
      deadlineCountdownEl.textContent = "EXPIRED";
      return;
    }
    const totalSec = Math.floor(msLeft / 1000);
    const hrs = Math.floor(totalSec / 3600);
    const mins = Math.floor((totalSec % 3600) / 60);
    const secs = totalSec % 60;
    deadlineCountdownEl.textContent = hrs > 0
      ? `${hrs}h ${String(mins).padStart(2, "0")}m`
      : `${String(mins).padStart(2, "0")}:${String(secs).padStart(2, "0")}`;
  }

  async function checkHealth() {
    try {
      const resp = await fetch("/api/health");
      const h = await resp.json();
      if (h.stripe_configured && h.webhook_secret_configured) {
        healthDot.classList.remove("warn");
        healthText.textContent = "Stripe & Webhooks Ready";
      } else if (h.stripe_configured) {
        healthDot.classList.add("warn");
        healthText.textContent = "Stripe Ready (Webhook Unset)";
      } else {
        healthDot.classList.add("warn");
        healthText.textContent = "Configure .env Keys";
      }
    } catch {
      healthDot.classList.add("warn");
      healthText.textContent = "Health Check Offline";
    }
  }

  document.querySelectorAll(".copy-card-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const original = btn.textContent;
      try {
        await navigator.clipboard.writeText(btn.dataset.card);
        btn.textContent = "Copied!";
        setTimeout(() => { btn.textContent = original; }, 1400);
      } catch {
        window.prompt("Copy test card number:", btn.dataset.card);
      }
    });
  });

  countdownTimer = setInterval(() => updateCountdownDisplay(previousLocked === true), 1000);
  checkHealth();

  // Initial render & resume booking from ?booking_id=...
  updateCurrencyAndModeUI();
  renderParticipants();

  const urlParams = new URLSearchParams(window.location.search);
  const initialBookingId = urlParams.get("booking_id");
  const returnedFromCheckout = urlParams.has("session_id");
  if (initialBookingId) {
    fetchBooking(initialBookingId, returnedFromCheckout)
      .then(() => {
        appendActivity(`Resumed tracking booking ${initialBookingId}.`);
        startPolling(initialBookingId);
      })
      .catch((err) => showFormError(err.message));
  }
})();
