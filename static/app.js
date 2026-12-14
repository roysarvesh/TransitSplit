(() => {
  const ZERO_DECIMAL = new Set([
    "bif", "clp", "djf", "gnf", "jpy", "kmf", "krw",
    "mga", "pyg", "rwf", "ugx", "vnd", "vuv", "xaf", "xof", "xpf"
  ]);

  const CURRENCY_NOTES = {
    usd: "USD settles in cents (2 decimals). Dynamic payment methods adapt to each buyer's locale.",
    eur: "EUR supports SEPA/card methods depending on your Stripe Dashboard payment method settings.",
    gbp: "GBP settles in pence (2 decimals). Ideal for UK & Eurostar group bookings.",
    sgd: "SGD settles in cents (2 decimals). Supports cards and regional wallets enabled on Stripe.",
    aud: "AUD settles in cents (2 decimals).",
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
    sgd3: {
      title: "Tokyo Rail / Weighted Split",
      totalamount: "300.00",
      currency: "sgd",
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
  const modeInputs = document.querySelectorAll('input[name="mode"]');
  const modeMicrocopy = document.getElementById("modeMicrocopy");
  const guardrailNote = document.getElementById("guardrailNote");
  const manualCaptureToggle = document.getElementById("manualCaptureToggle");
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
  const lockPill = document.getElementById("lockPill");
  const progressLabel = document.getElementById("progressLabel");
  const pollLabel = document.getElementById("pollLabel");
  const progressTrack = document.getElementById("progressTrack");
  const progressFill = document.getElementById("progressFill");
  const refreshNowBtn = document.getElementById("refreshNowBtn");
  const captureHoldsBtn = document.getElementById("captureHoldsBtn");
  const cancelHoldsBtn = document.getElementById("cancelHoldsBtn");
  const editSplitBtn = document.getElementById("editSplitBtn");
  const cancelEditBtn = document.getElementById("cancelEditBtn");
  const editLockNote = document.getElementById("editLockNote");
  const savedSplitsSelect = document.getElementById("savedSplitsSelect");
  const deleteSplitBtn = document.getElementById("deleteSplitBtn");
  const shareList = document.getElementById("shareList");
  const activityList = document.getElementById("activityList");
  const showLogs = document.getElementById("showLogs");
  const activityPanel = document.getElementById("activityPanel");
  const liveAnnouncer = document.getElementById("liveAnnouncer");

  // State
  const COUNTRY_CODES = [
    ["+1", "+1 (US/CA)"],
    ["+44", "+44 (UK)"],
    ["+65", "+65 (SG)"],
    ["+61", "+61 (AU)"],
    ["+49", "+49 (DE)"],
    ["+33", "+33 (FR)"],
    ["+91", "+91 (IN)"],
    ["+81", "+81 (JP)"],
    ["+971", "+971 (UAE)"]
  ];

  function buildCountryCodeSelect(selectedCode, onChange) {
    const sel = document.createElement("select");
    sel.setAttribute("aria-label", "Country code");
    for (const [val, label] of COUNTRY_CODES) {
      const opt = document.createElement("option");
      opt.value = val;
      opt.textContent = label;
      if (val === selectedCode) opt.selected = true;
      sel.appendChild(opt);
    }
    sel.addEventListener("change", (e) => onChange(e.target.value));
    return sel;
  }

  let participants = [
    { name: "Alice", email: "", country_code: "+1", phone_number: "", weight: 1 },
    { name: "Bob", email: "", country_code: "+1", phone_number: "", weight: 1 },
    { name: "Charlie", email: "", country_code: "+1", phone_number: "", weight: 1 }
  ];
  let activeBookingId = null;
  let currentBookingData = null;
  let editingBookingId = null;
  let pollTimer = null;
  let previousShareStatuses = {};
  let previousLocked = null;
  let pollInFlight = false;
  let pollGeneration = 0;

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
    participantList.replaceChildren();

    participants.forEach((member, idx) => {
      const row = document.createElement("div");
      row.className = `participant-row${useWeights ? " with-weight" : ""}`;
      row.style.gridTemplateColumns = useWeights
        ? "1fr 1.1fr 115px 1fr 78px auto auto"
        : "1fr 1.1fr 115px 1fr auto auto";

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

      const emailInput = document.createElement("input");
      emailInput.type = "email";
      emailInput.placeholder = "email@example.com";
      emailInput.value = member.email || "";
      emailInput.required = true;
      emailInput.setAttribute("aria-label", `Participant ${idx + 1} email`);
      emailInput.addEventListener("input", (e) => {
        participants[idx].email = e.target.value;
      });
      row.appendChild(emailInput);

      const ccSelect = buildCountryCodeSelect(member.country_code || "+1", (val) => {
        participants[idx].country_code = val;
      });
      row.appendChild(ccSelect);

      const phoneInput = document.createElement("input");
      phoneInput.type = "tel";
      phoneInput.placeholder = "Phone (e.g. 5550109988)";
      phoneInput.value = member.phone_number || "";
      phoneInput.required = true;
      phoneInput.setAttribute("aria-label", `Participant ${idx + 1} phone number`);
      phoneInput.addEventListener("input", (e) => {
        participants[idx].phone_number = e.target.value;
      });
      row.appendChild(phoneInput);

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
    if (!activityList) return;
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
    currentBookingData = booking;
    trackerEmpty.classList.add("hidden");
    if (editSplitBtn) editSplitBtn.classList.toggle("hidden", booking.paidcount > 0);
    if (editLockNote) editLockNote.classList.toggle("hidden", booking.paidcount === 0);
    runSettlementGuard(booking.bookingid);
    trackerContent.classList.remove("hidden");

    bookingTitleEl.textContent = booking.title;
    bookingIdEl.textContent = booking.bookingid;
    bookingTotalEl.textContent = booking.totalamount;
    const modeLabel = booking.mode === "checkout" ? "Checkout Session" : "Payment Link";
    bookingModeEl.textContent = booking.capture_method === "manual" ? `${modeLabel} (Hold & Capture)` : modeLabel;
    activeBookingId = booking.bookingid;

    const bookingDueWrap = document.getElementById("bookingDueWrap");
    const bookingDueText = document.getElementById("bookingDueText");
    if (bookingDueWrap && bookingDueText) {
      if (booking.due_at) {
        let suffix = "";
        if (!booking.locked && typeof booking.days_remaining === "number") {
          suffix = booking.is_overdue
            ? ` (Overdue by ${Math.abs(booking.days_remaining)}d)`
            : ` (${booking.days_remaining}d left)`;
        }
        bookingDueText.textContent = `${booking.due_at}${suffix}`;
        bookingDueText.style.color = booking.is_overdue ? "var(--red, #dc2626)" : "";
        bookingDueWrap.classList.remove("hidden");
      } else {
        bookingDueWrap.classList.add("hidden");
      }
    }

    const canDelete = booking.paidcount === 0;
    deleteSplitBtn.classList.toggle("hidden", !canDelete);
    deleteSplitBtn.hidden = !canDelete;
    deleteSplitBtn.disabled = !canDelete;

    const showHoldsActions = booking.capture_method === "manual" && (booking.authorizedcount || 0) > 0;
    if (captureHoldsBtn) captureHoldsBtn.classList.toggle("hidden", !showHoldsActions);
    if (cancelHoldsBtn) cancelHoldsBtn.classList.toggle("hidden", !(showHoldsActions && booking.paidcount === 0));

    const pct = booking.totalshares > 0
      ? Math.round((booking.paidcount / booking.totalshares) * 100)
      : 0;
    progressLabel.textContent = `${booking.paidcount} / ${booking.totalshares} shares paid`;
    progressFill.style.setProperty("--progress", `${pct}%`);
    progressFill.style.width = `${pct}%`;
    progressFill.classList.toggle("complete", Boolean(booking.locked));
    if (progressTrack) progressTrack.setAttribute("aria-valuenow", String(pct));

    if (booking.locked) {
      lockPill.className = "status-pill pill-paid";
      lockPill.textContent = "LOCKED — SETTLED";
      pollLabel.textContent = "Settlement complete";
      stopPolling();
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

    shareList.replaceChildren();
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
      const creditSuffix = share.creditedcents && share.creditedcents > 0 ? ` • Credited ${share.creditedformatted}` : "";
      const remindedSuffix = share.reminder_count && share.reminder_count > 0 ? ` • Reminded ${share.reminder_count}x` : "";
      const contactLine = [share.email, share.phone_e164].filter(Boolean).join(" • ");
      subEl.textContent = `${share.shareid}${contactLine ? ` • ${contactLine}` : ""}${attemptsSuffix}${creditSuffix}${remindedSuffix}`;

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
      if (share.status === "paid") {
        const creditBtn = document.createElement("button");
        creditBtn.type = "button";
        creditBtn.className = "btn btn-secondary";
        creditBtn.textContent = "Issue Credit";
        creditBtn.addEventListener("click", async () => {
          const defaultAmt = "5.00";
          const raw = window.prompt(
            `Enter customer balance credit amount (${(booking.currency || "usd").toUpperCase()}):`,
            defaultAmt
          );
          if (raw === null) return;
          const amount = raw.trim();
          if (!amount) return;
          clearTrackerError();
          creditBtn.disabled = true;
          creditBtn.textContent = "Crediting...";
          try {
            const resp = await fetch(
              `/api/bookings/${encodeURIComponent(booking.bookingid)}/shares/${encodeURIComponent(share.shareid)}/credit`,
              {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ amount })
              }
            );
            const updated = await resp.json();
            if (!resp.ok) throw new Error(updated.error || "Failed to apply customer credit");
            appendActivity(`Applied balance credit for ${share.name}.`);
            renderBooking(updated);
          } catch (err) {
            showTrackerError(err.message);
            creditBtn.disabled = false;
            creditBtn.textContent = "Issue Credit";
          }
        });
        actions.appendChild(creditBtn);
      }
      if (share.status !== "paid") {
        const remindStatus = document.createElement("span");
        remindStatus.className = "reminder-status";
        remindStatus.setAttribute("aria-live", "polite");

        const remindBtn = document.createElement("button");
        remindBtn.type = "button";
        remindBtn.className = "btn btn-secondary";
        remindBtn.textContent = "Send Reminder";
        if (!share.email) {
          remindBtn.title = "Add an email to send a reminder";
        }
        remindBtn.addEventListener("click", () => {
          sendShareReminder(share.shareid, share.name, share.email, remindStatus, remindBtn);
        });
        actions.appendChild(remindBtn);
        actions.appendChild(remindStatus);
      }
      if (share.status !== "paid" && !booking.locked) {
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

      const editContactBtn = document.createElement("button");
      editContactBtn.type = "button";
      editContactBtn.className = "btn btn-secondary";
      editContactBtn.textContent = "Edit Contact";
      actions.appendChild(editContactBtn);

      card.appendChild(main);
      card.appendChild(actions);

      // Inline contact edit row
      const contactEditRow = document.createElement("div");
      contactEditRow.className = "hidden";
      contactEditRow.style.width = "100%";
      contactEditRow.style.display = "grid";
      contactEditRow.style.gridTemplateColumns = "1.2fr 110px 1fr auto auto";
      contactEditRow.style.gap = "8px";
      contactEditRow.style.marginTop = "10px";

      const ceEmail = document.createElement("input");
      ceEmail.type = "email";
      ceEmail.value = share.email || "";
      ceEmail.placeholder = "email@example.com";
      let ceCCVal = share.country_code || "+1";
      const ceCC = buildCountryCodeSelect(ceCCVal, (v) => { ceCCVal = v; });
      const cePhone = document.createElement("input");
      cePhone.type = "tel";
      cePhone.value = share.phone_number || "";
      cePhone.placeholder = "Phone number";

      const ceSave = document.createElement("button");
      ceSave.type = "button";
      ceSave.className = "btn btn-checkout";
      ceSave.textContent = "Save";

      const ceCancel = document.createElement("button");
      ceCancel.type = "button";
      ceCancel.className = "btn btn-secondary";
      ceCancel.textContent = "Cancel";

      editContactBtn.addEventListener("click", () => {
        contactEditRow.classList.toggle("hidden");
      });
      ceCancel.addEventListener("click", () => {
        contactEditRow.classList.add("hidden");
      });
      ceSave.addEventListener("click", async () => {
        clearTrackerError();
        ceSave.disabled = true;
        try {
          const resp = await fetch(`/api/shares/${encodeURIComponent(share.shareid)}/contact`, {
            method: "PATCH",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
              email: ceEmail.value.trim(),
              country_code: ceCCVal,
              phone_number: cePhone.value.trim()
            })
          });
          const updated = await resp.json();
          if (!resp.ok) throw new Error(updated.error || "Failed to update contact");
          appendActivity(`Updated contact details for ${share.name}.`);
          renderBooking(updated);
        } catch (err) {
          showTrackerError(err.message);
          ceSave.disabled = false;
        }
      });

      contactEditRow.appendChild(ceEmail);
      contactEditRow.appendChild(ceCC);
      contactEditRow.appendChild(cePhone);
      contactEditRow.appendChild(ceSave);
      contactEditRow.appendChild(ceCancel);
      card.appendChild(contactEditRow);
      shareList.appendChild(card);
    }
  }

  async function refreshBookingList(preferredBookingId = activeBookingId) {
    const resp = await fetch("/api/bookings");
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || "Failed to load saved splits");

    const bookings = data.bookings || [];
    savedSplitsSelect.replaceChildren();
    if (bookings.length === 0) {
      const option = document.createElement("option");
      option.value = "";
      option.textContent = "No saved splits";
      savedSplitsSelect.appendChild(option);
      savedSplitsSelect.disabled = true;
      return bookings;
    }

    for (const booking of bookings) {
      const option = document.createElement("option");
      option.value = booking.bookingid;
      const state = booking.locked ? "SETTLED" : "OPEN";
      option.textContent = `${booking.title} — ${booking.paidcount}/${booking.totalshares} paid · ${state}`;
      savedSplitsSelect.appendChild(option);
    }
    savedSplitsSelect.disabled = false;
    const selected = bookings.find((booking) => booking.bookingid === preferredBookingId) || bookings[0];
    savedSplitsSelect.value = selected.bookingid;
    return bookings;
  }

  async function fetchBooking(bookingId) {
    const resp = await fetch(`/api/bookings/${encodeURIComponent(bookingId)}`);
    const data = await resp.json();
    if (!resp.ok) throw new Error(data.error || "Failed to load booking");
    renderBooking(data);
    await refreshBookingList(bookingId);
    return data;
  }

  function stopPolling() {
    pollGeneration += 1;
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function startPolling(bookingId) {
    stopPolling();
    activeBookingId = bookingId;
    const generation = pollGeneration;
    pollLabel.textContent = "Auto-polling every 3s";
    pollTimer = setInterval(async () => {
      if (!activeBookingId || pollInFlight || generation !== pollGeneration) return;
      const requestedId = activeBookingId;
      pollInFlight = true;
      try {
        await fetchBooking(requestedId);
      } catch (err) {
        showTrackerError(err.message);
      } finally {
        pollInFlight = false;
      }
    }, 3000);
  }

  function applyPreset(key) {
    const preset = PRESETS[key];
    if (!preset) return;
    titleInput.value = preset.title;
    amountInput.value = preset.totalamount;
    currencySelect.value = preset.currency;
    const modeRadio = document.querySelector(`input[name="mode"][value="${preset.mode}"]`);
    if (modeRadio) modeRadio.checked = true;
    participants = preset.members.map((m) => ({ email: "", ...m }));
    const hasCustom = participants.some((m) => m.weight !== participants[0].weight);
    customWeightsToggle.checked = hasCustom;
    clearFormError();
    updateCurrencyAndModeUI();
    renderParticipants();
  }

  async function sendShareReminder(shareId, memberName, existingEmail, statusEl, triggerBtn) {
    clearTrackerError();
    if (triggerBtn) triggerBtn.disabled = true;
    try {
      const resp = await fetch(`/api/shares/${encodeURIComponent(shareId)}/remind`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: "{}"
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Failed to send reminder");
      if (data.status === "fallback" && data.mailto_url) {
        window.location.href = data.mailto_url;
        if (statusEl) statusEl.textContent = "Email + Phone draft ready";
      } else if (statusEl) {
        statusEl.textContent = "Email + Phone sent";
      }
      if (statusEl) statusEl.classList.add("show");
      appendActivity(`Reminder (${data.email_status || data.status} / ${data.sms_status || "fallback"}) for ${memberName}.`);
      setTimeout(() => {
        if (statusEl) statusEl.classList.remove("show");
        if (activeBookingId) fetchBooking(activeBookingId).catch(() => {});
      }, 1800);
    } catch (err) {
      showTrackerError(err.message);
    } finally {
      if (triggerBtn) triggerBtn.disabled = false;
    }
  }

  // Event Listeners
  document.querySelectorAll(".builder-panel .preset-btn").forEach((btn) => {
    btn.addEventListener("click", () => applyPreset(btn.dataset.preset));
  });

  amountInput.addEventListener("input", updatePreview);
  currencySelect.addEventListener("change", updateCurrencyAndModeUI);
  modeInputs.forEach((input) => input.addEventListener("change", updateCurrencyAndModeUI));
  if (includeEmailsToggle) includeEmailsToggle.addEventListener("change", renderParticipants);
  customWeightsToggle.addEventListener("change", renderParticipants);

  addParticipantBtn.addEventListener("click", () => {
    participants.push({ name: `Member ${participants.length + 1}`, email: "", country_code: "+1", phone_number: "", weight: 1 });
    renderParticipants();
  });

  refreshNowBtn.addEventListener("click", () => {
    if (!activeBookingId) return;
    clearTrackerError();
    fetchBooking(activeBookingId)
      .then(() => appendActivity("Refreshed status; payments are verified by Stripe webhooks."))
      .catch((err) => showTrackerError(err.message));
  });

  savedSplitsSelect.addEventListener("change", async () => {
    const bookingId = savedSplitsSelect.value;
    if (!bookingId) return;
    stopPolling();
    previousShareStatuses = {};
    previousLocked = null;
    activityList.replaceChildren();
    try {
      const booking = await fetchBooking(bookingId);
      appendActivity(`Opened saved split ${bookingId}.`);
      if (!booking.locked) startPolling(bookingId);
      const url = new URL(window.location.href);
      url.searchParams.set("booking_id", bookingId);
      url.searchParams.delete("session_id");
      window.history.replaceState({}, "", url);
    } catch (err) {
      showTrackerError(err.message);
    }
  });

  showLogs.addEventListener("change", () => {
    activityPanel.hidden = !showLogs.checked;
    localStorage.setItem("transitsplit_show_logs", String(showLogs.checked));
  });
  showLogs.checked = localStorage.getItem("transitsplit_show_logs") === "true";
  activityPanel.hidden = !showLogs.checked;

  deleteSplitBtn.addEventListener("click", async () => {
    if (!activeBookingId || deleteSplitBtn.disabled) return;
    if (!window.confirm("Delete this unpaid split? This removes it from your saved splits.")) return;

    const bookingId = activeBookingId;
    deleteSplitBtn.disabled = true;
    clearTrackerError();
    try {
      const resp = await fetch(`/api/bookings/${encodeURIComponent(bookingId)}`, { method: "DELETE" });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || "Failed to delete split");

      stopPolling();
      activeBookingId = null;
      previousShareStatuses = {};
      previousLocked = null;
      const bookings = await refreshBookingList(null);
      const url = new URL(window.location.href);
      url.searchParams.delete("booking_id");
      url.searchParams.delete("session_id");
      window.history.replaceState({}, "", url);

      if (bookings.length > 0) {
        activityList.replaceChildren();
        const booking = await fetchBooking(bookings[0].bookingid);
        if (!booking.locked) startPolling(bookings[0].bookingid);
      } else {
        trackerContent.classList.add("hidden");
        trackerEmpty.classList.remove("hidden");
        splitForm.reset();
        participants = [
          { name: "Alice", email: "", weight: 1 },
          { name: "Bob", email: "", weight: 1 },
          { name: "Charlie", email: "", weight: 1 }
        ];
        updateCurrencyAndModeUI();
        renderParticipants();
      }
    } catch (err) {
      let message = err.message;
      try {
        if (activeBookingId === bookingId) await fetchBooking(bookingId);
      } catch (refreshError) {
        message = `${message}. Could not refresh split status: ${refreshError.message}`;
      }
      if (!deleteSplitBtn.classList.contains("hidden")) deleteSplitBtn.disabled = false;
      showTrackerError(message);
    }
  });

  if (captureHoldsBtn) {
    captureHoldsBtn.addEventListener("click", async () => {
      if (!activeBookingId) return;
      clearTrackerError();
      captureHoldsBtn.disabled = true;
      captureHoldsBtn.textContent = "Capturing...";
      try {
        const resp = await fetch(`/api/bookings/${encodeURIComponent(activeBookingId)}/capture`, { method: "POST" });
        const updated = await resp.json();
        if (!resp.ok) throw new Error(updated.error || "Failed to capture holds");
        appendActivity(`Captured authorized holds for ${updated.bookingid}.`);
        renderBooking(updated);
        await refreshBookingList(updated.bookingid);
      } catch (err) {
        showTrackerError(err.message);
      } finally {
        captureHoldsBtn.disabled = false;
        captureHoldsBtn.textContent = "Capture Holds";
      }
    });
  }

  if (cancelHoldsBtn) {
    cancelHoldsBtn.addEventListener("click", async () => {
      if (!activeBookingId) return;
      if (!window.confirm("Release all uncaptured authorization holds for this group booking?")) return;
      clearTrackerError();
      cancelHoldsBtn.disabled = true;
      cancelHoldsBtn.textContent = "Releasing...";
      try {
        const resp = await fetch(`/api/bookings/${encodeURIComponent(activeBookingId)}/cancel-holds`, { method: "POST" });
        const updated = await resp.json();
        if (!resp.ok) throw new Error(updated.error || "Failed to release holds");
        appendActivity(`Released uncaptured holds for ${updated.bookingid}.`);
        renderBooking(updated);
      } catch (err) {
        showTrackerError(err.message);
      } finally {
        cancelHoldsBtn.disabled = false;
        cancelHoldsBtn.textContent = "Release Holds";
      }
    });
  }

  if (editSplitBtn) {
    editSplitBtn.addEventListener("click", () => {
      if (!currentBookingData || currentBookingData.paidcount > 0) return;
      editingBookingId = currentBookingData.bookingid;
      titleInput.value = currentBookingData.title;
      amountInput.value = (Number(currentBookingData.totalcents || 0) / 100).toFixed(2);
      currencySelect.value = (currentBookingData.currency || "usd").toLowerCase();
      const modeRadio = document.querySelector(`input[name="mode"][value="${currentBookingData.mode}"]`);
      if (modeRadio) modeRadio.checked = true;

      participants = (currentBookingData.shares || []).map((s) => ({
        name: s.name,
        email: s.email || "",
        country_code: s.country_code || "+1",
        phone_number: s.phone_number || "",
        weight: Number(s.weight) || 1
      }));
      const hasCustom = participants.some((m) => m.weight !== participants[0].weight);
      const hasEmails = participants.some((m) => Boolean(m.email));
      customWeightsToggle.checked = hasCustom;
      if (includeEmailsToggle) includeEmailsToggle.checked = hasEmails;
      if (manualCaptureToggle) manualCaptureToggle.checked = currentBookingData.capture_method === "manual";

      updateCurrencyAndModeUI();
      renderParticipants();
      if (cancelEditBtn) cancelEditBtn.classList.remove("hidden");
      submitLabel.textContent = "Save Split Changes";
      document.getElementById("stage-01").scrollIntoView({ behavior: "smooth", block: "start" });
    });
  }

  if (cancelEditBtn) {
    cancelEditBtn.addEventListener("click", () => {
      editingBookingId = null;
      cancelEditBtn.classList.add("hidden");
      submitLabel.textContent = "Generate participant links";
    });
  }

  splitForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    clearFormError();

    const cleanedMembers = participants
      .map((m) => ({
        name: m.name.trim(),
        email: (m.email || "").trim(),
        country_code: (m.country_code || "+1").trim(),
        phone_number: (m.phone_number || "").trim(),
        weight: customWeightsToggle.checked ? Number(m.weight) : 1
      }))
      .filter((m) => m.name.length > 0);

    if (cleanedMembers.length === 0) {
      showFormError("Please add at least one participant with a name.");
      return;
    }

    for (const m of cleanedMembers) {
      if (!m.email || !m.email.includes("@")) {
        showFormError(`Please enter a valid email address for ${m.name}.`);
        return;
      }
      if (!m.country_code || m.phone_number.replace(/\D/g, "").length < 6) {
        showFormError(`Please enter a valid country code and phone number for ${m.name}.`);
        return;
      }
    }

    if (customWeightsToggle.checked && cleanedMembers.some((m) => !Number.isFinite(m.weight) || m.weight <= 0)) {
      showFormError("All custom weights must be positive numbers.");
      return;
    }

    submitBtn.disabled = true;
    submitSpinner.classList.remove("hidden");
    const isEditing = Boolean(editingBookingId);
    submitLabel.textContent = isEditing ? "Saving Split Changes..." : "Creating Stripe Shares...";

    try {
      const targetUrl = isEditing
        ? `/api/bookings/${encodeURIComponent(editingBookingId)}`
        : "/api/splits";
      const resp = await fetch(targetUrl, {
        method: isEditing ? "PATCH" : "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          title: titleInput.value.trim(),
          totalamount: amountInput.value,
          currency: currencySelect.value,
          mode: selectedMode(),
          due_at: document.getElementById("dueAt") ? document.getElementById("dueAt").value : "",
          manual_capture: Boolean(manualCaptureToggle && manualCaptureToggle.checked),
          members: cleanedMembers
        })
      });
      const data = await resp.json();
      if (!resp.ok) throw new Error(data.error || (isEditing ? "Unable to update split" : "Unable to create split"));
      if (!data.bookingid || !Array.isArray(data.shares) || data.shares.length === 0) {
        throw new Error("The server created no participant links. Check the Stripe configuration and try again.");
      }

      if (isEditing) {
        editingBookingId = null;
        if (cancelEditBtn) cancelEditBtn.classList.add("hidden");
      }
      previousShareStatuses = {};
      previousLocked = false;
      activityList.replaceChildren();
      appendActivity(
        isEditing
          ? `Updated booking ${data.bookingid} with fresh Stripe links.`
          : `Created booking ${data.bookingid} (${data.totalshares} shares via ${data.mode}).`
      );
      renderBooking(data);
      document.getElementById("stage-02").scrollIntoView({ behavior: "smooth", block: "start" });
      await refreshBookingList(data.bookingid);
      startPolling(data.bookingid);

      const url = new URL(window.location.href);
      url.searchParams.set("booking_id", data.bookingid);
      window.history.replaceState({}, "", url);
      document.getElementById("stage-02").scrollIntoView({ behavior: "smooth", block: "start" });
    } catch (err) {
      showFormError(err.message);
    } finally {
      submitBtn.disabled = false;
      submitSpinner.classList.add("hidden");
      submitLabel.textContent = editingBookingId ? "Save Split Changes" : "Generate participant links";
    }
  });

  async function checkHealth() {
    try {
      const resp = await fetch("/api/health");
      const h = await resp.json();
      if (healthDot && healthText) {
        if (h.stripe_configured && h.webhook_secret_configured) {
          healthDot.classList.remove("warn");
          healthText.textContent = "Ready";
        } else {
          healthDot.classList.add("warn");
          healthText.textContent = "Setup Required";
        }
      }
      if (configSetupBanner) {
        if (!h.stripe_configured || !h.webhook_secret_configured) {
          configSetupBanner.textContent = "Stripe keys are not configured. Set STRIPE_SECRET_KEY and STRIPE_WEBHOOK_SECRET in .env.";
          configSetupBanner.classList.remove("hidden");
        } else {
          configSetupBanner.classList.add("hidden");
        }
      }
    } catch {
      if (healthDot && healthText) {
        healthDot.classList.add("warn");
        healthText.textContent = "Offline";
      }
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

  // --- Auth & AI Agent Wiring ---
  const authPortal = document.getElementById("authPortal");
  const appWorkspace = document.getElementById("appWorkspace");
  const authChip = document.getElementById("authChip");
  const authUserLabel = document.getElementById("authUserLabel");
  const authLogoutBtn = document.getElementById("authLogoutBtn");
  const tabLoginBtn = document.getElementById("tabLoginBtn");
  const tabRegisterBtn = document.getElementById("tabRegisterBtn");
  const authError = document.getElementById("authError");
  const authForm = document.getElementById("authForm");
  const authNameField = document.getElementById("authNameField");
  const authPhoneField = document.getElementById("authPhoneField");
  const authNameInput = document.getElementById("authName");
  const authEmailInput = document.getElementById("authEmail");
  const authPhoneInput = document.getElementById("authPhone");
  const authPasswordInput = document.getElementById("authPassword");
  const authSubmitBtn = document.getElementById("authSubmitBtn");
  const googleSignInContainer = document.getElementById("googleSignInContainer");
  const configSetupBanner = document.getElementById("configSetupBanner");

  const aiPromptInput = document.getElementById("aiPromptInput");
  const aiParseBtn = document.getElementById("aiParseBtn");
  const guardPanel = document.getElementById("guardPanel");
  const guardSource = document.getElementById("guardSource");
  const guardRecommendations = document.getElementById("guardRecommendations");
  const nudgeBtn = document.getElementById("nudgeBtn");
  const nudgePanel = document.getElementById("nudgePanel");
  const nudgeSummary = document.getElementById("nudgeSummary");
  const nudgeRecommendations = document.getElementById("nudgeRecommendations");
  const nudgeList = document.getElementById("nudgeList");
  const remindAllBtn = document.getElementById("remindAllBtn");
  const remindAllStatus = document.getElementById("remindAllStatus");
  const landingPreviewAmount = document.getElementById("landingPreviewAmount");
  const landingPreviewRows = document.getElementById("landingPreviewRows");
  const landingPreviewTotal = document.getElementById("landingPreviewTotal");
  const landingUsePresetBtn = document.getElementById("landingUsePresetBtn");
  let activeLandingPresetKey = "usd3";

  let authMode = "login";
  let currentUser = null;

  function setAuthMode(nextMode) {
    authMode = nextMode;
    const isReg = nextMode === "register";
    authSubmitBtn.textContent = isReg ? "Create Account" : "Sign In";
    authNameField.classList.toggle("hidden", !isReg);
    authPhoneField.classList.toggle("hidden", !isReg);
    tabLoginBtn.setAttribute("aria-selected", String(!isReg));
    tabRegisterBtn.setAttribute("aria-selected", String(isReg));
    authError.classList.add("hidden");
  }

  const notifWrap = document.getElementById("notifWrap");
  const notifBtn = document.getElementById("notifBtn");
  const notifBadge = document.getElementById("notifBadge");
  const notifDrawer = document.getElementById("notifDrawer");
  const notifList = document.getElementById("notifList");
  const notifMarkReadBtn = document.getElementById("notifMarkReadBtn");
  const notifToast = document.getElementById("notifToast");

  const adminViewToggle = document.getElementById("adminViewToggle");
  const adminDashboard = document.getElementById("adminDashboard");
  const adminKpiUsers = document.getElementById("adminKpiUsers");
  const adminKpiSplits = document.getElementById("adminKpiSplits");
  const adminKpiPaid = document.getElementById("adminKpiPaid");
  const adminKpiPending = document.getElementById("adminKpiPending");
  const adminKpiLogs = document.getElementById("adminKpiLogs");
  const adminUserSearch = document.getElementById("adminUserSearch");
  const adminUsersList = document.getElementById("adminUsersList");
  const adminUserDetail = document.getElementById("adminUserDetail");
  const adminLogUserFilter = document.getElementById("adminLogUserFilter");
  const adminLogBookingFilter = document.getElementById("adminLogBookingFilter");
  const adminLogStatusFilter = document.getElementById("adminLogStatusFilter");
  const adminLogsRefreshBtn = document.getElementById("adminLogsRefreshBtn");
  const adminLogsList = document.getElementById("adminLogsList");

  let adminShowingWorkspace = false;
  let lastNotifIdSeen = 0;
  let notifPollTimer = null;

  function showNotifToast(text) {
    if (!notifToast) return;
    notifToast.textContent = text;
    notifToast.classList.remove("hidden");
    setTimeout(() => notifToast.classList.add("hidden"), 4500);
  }

  async function fetchNotifications() {
    if (!currentUser || !notifWrap) return;
    try {
      const resp = await fetch("/api/notifications");
      if (!resp.ok) return;
      const data = await resp.json();
      const items = data.notifications || [];
      const unread = data.unread_count || 0;
      if (notifBadge) {
        notifBadge.textContent = String(unread);
        notifBadge.classList.toggle("hidden", unread === 0);
      }
      if (notifList) {
        notifList.replaceChildren();
        if (items.length === 0) {
          const emptyLi = document.createElement("li");
          emptyLi.className = "notif-item";
          emptyLi.textContent = "No payment notifications yet.";
          notifList.appendChild(emptyLi);
        } else {
          for (const item of items) {
            const li = document.createElement("li");
            li.className = `notif-item${item.is_read ? "" : " unread"}`;
            li.textContent = item.message;
            notifList.appendChild(li);
          }
        }
      }
      const newestUnread = items.find((i) => !i.is_read);
      if (newestUnread && newestUnread.id > lastNotifIdSeen) {
        if (lastNotifIdSeen > 0) showNotifToast(newestUnread.message);
        lastNotifIdSeen = newestUnread.id;
      } else if (items.length > 0 && lastNotifIdSeen === 0) {
        lastNotifIdSeen = items[0].id;
      }
    } catch {
      // Ignore transient polling errors
    }
  }

  if (notifBtn && notifDrawer) {
    notifBtn.addEventListener("click", () => {
      notifDrawer.classList.toggle("hidden");
    });
  }
  if (notifMarkReadBtn) {
    notifMarkReadBtn.addEventListener("click", async () => {
      await fetch("/api/notifications/read", { method: "POST", headers: { "Content-Type": "application/json" }, body: "{}" });
      await fetchNotifications();
    });
  }

  async function loadAdminUsers() {
    if (!adminUsersList) return;
    const q = adminUserSearch ? adminUserSearch.value.trim() : "";
    const resp = await fetch(`/api/admin/users?q=${encodeURIComponent(q)}`);
    if (!resp.ok) return;
    const data = await resp.json();
    adminUsersList.replaceChildren();
    for (const u of data.users || []) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "admin-user-row";
      const left = document.createElement("span");
      left.textContent = `${u.name} (${u.email})`;
      const right = document.createElement("span");
      right.className = "mono";
      right.textContent = `${u.role} • ${u.split_count} splits`;
      btn.appendChild(left);
      btn.appendChild(right);
      btn.addEventListener("click", () => loadAdminUserDetail(u.id));
      adminUsersList.appendChild(btn);
    }
  }

  async function loadAdminUserDetail(userId) {
    if (!adminUserDetail) return;
    const resp = await fetch(`/api/admin/users/${encodeURIComponent(userId)}`);
    if (!resp.ok) return;
    const data = await resp.json();
    const u = data.user;
    adminUserDetail.classList.remove("hidden");
    adminUserDetail.replaceChildren();
    const title = document.createElement("strong");
    title.textContent = `${u.name} — ${u.email} (${u.role}, ${u.auth_type})`;
    const meta = document.createElement("div");
    meta.className = "card-subtitle";
    meta.textContent = `ID: ${u.id} • Phone: ${u.phone || "—"} • Splits: ${(data.splits || []).length} • Logs: ${(data.logs || []).length}`;
    adminUserDetail.appendChild(title);
    adminUserDetail.appendChild(meta);

    if ((data.splits || []).length > 0) {
      const list = document.createElement("div");
      list.style.display = "flex";
      list.style.flexDirection = "column";
      list.style.gap = "6px";
      list.style.marginTop = "10px";
      for (const s of data.splits) {
        const row = document.createElement("div");
        row.style.display = "flex";
        row.style.justifyContent = "space-between";
        row.style.alignItems = "center";
        row.style.gap = "8px";
        row.style.padding = "6px 8px";
        row.style.border = "1px solid var(--line)";
        const info = document.createElement("span");
        info.className = "mono";
        info.textContent = `${s.bookingid} • ${s.title} (${s.totalamount}) • ${s.paidcount}/${s.totalshares} paid`;
        const delBtn = document.createElement("button");
        delBtn.type = "button";
        delBtn.className = "btn btn-reissue";
        delBtn.style.padding = "4px 8px";
        delBtn.style.fontSize = "0.7rem";
        delBtn.textContent = "Admin Delete Split";
        delBtn.addEventListener("click", async () => {
          const warn = s.paidcount > 0
            ? `ADMIN OVERRIDE: '${s.title}' has ${s.paidcount} paid share(s). Delete anyway?`
            : `Delete split '${s.title}' (${s.bookingid})?`;
          if (!window.confirm(warn)) return;
          delBtn.disabled = true;
          const delResp = await fetch(`/api/admin/bookings/${encodeURIComponent(s.bookingid)}`, {
            method: "DELETE"
          });
          if (delResp.ok) {
            showNotifToast(`Admin deleted split ${s.bookingid}.`);
            await loadAdminDashboard();
            await loadAdminUserDetail(u.id);
          } else {
            delBtn.disabled = false;
          }
        });
        row.appendChild(info);
        row.appendChild(delBtn);
        list.appendChild(row);
      }
      adminUserDetail.appendChild(list);
    }
  }

  async function loadAdminLogs() {
    if (!adminLogsList) return;
    const params = new URLSearchParams();
    if (adminLogUserFilter && adminLogUserFilter.value.trim()) params.set("user_id", adminLogUserFilter.value.trim());
    if (adminLogBookingFilter && adminLogBookingFilter.value.trim()) params.set("booking_id", adminLogBookingFilter.value.trim());
    if (adminLogStatusFilter && adminLogStatusFilter.value) params.set("status", adminLogStatusFilter.value);
    const resp = await fetch(`/api/admin/logs?${params.toString()}`);
    if (!resp.ok) return;
    const data = await resp.json();
    adminLogsList.replaceChildren();
    for (const log of data.logs || []) {
      const li = document.createElement("li");
      li.className = "activity-item";
      const msg = document.createElement("span");
      msg.textContent = `[${log.status}] ${log.user_email} • ${log.booking_id} — ${log.message}`;
      const ts = document.createElement("span");
      ts.className = "activity-time tabular";
      ts.textContent = (log.timestamp || "").slice(11, 19);
      li.appendChild(msg);
      li.appendChild(ts);
      adminLogsList.appendChild(li);
    }
  }

  async function loadAdminSplitwiseConnections() {
    const adminSplitwiseList = document.getElementById("adminSplitwiseList");
    if (!adminSplitwiseList) return;
    try {
      const resp = await fetch("/api/admin/splitwise-connections");
      if (!resp.ok) return;
      const data = await resp.json();
      adminSplitwiseList.replaceChildren();
      const conns = data.connections || [];
      if (!conns.length) {
        const li = document.createElement("li");
        li.className = "activity-item";
        li.textContent = "No Splitwise connections linked yet.";
        adminSplitwiseList.appendChild(li);
        return;
      }
      for (const c of conns) {
        const li = document.createElement("li");
        li.className = "activity-item";
        const msg = document.createElement("span");
        msg.textContent = `${c.user_email} → ${c.splitwise_name || c.splitwise_email} (synced: ${c.synced_items_count})`;
        const ts = document.createElement("span");
        ts.className = "activity-time tabular";
        ts.textContent = (c.last_synced_at || c.connected_at || "").slice(0, 16);
        li.appendChild(msg);
        li.appendChild(ts);
        adminSplitwiseList.appendChild(li);
      }
    } catch {
      // Ignore transient errors
    }
  }

  async function loadAdminDashboard() {
    if (!currentUser || currentUser.role !== "admin") return;
    try {
      const ovResp = await fetch("/api/admin/overview");
      if (ovResp.ok) {
        const ov = await ovResp.json();
        if (adminKpiUsers) adminKpiUsers.textContent = String(ov.total_users);
        if (adminKpiSplits) adminKpiSplits.textContent = String(ov.total_splits);
        if (adminKpiPaid) adminKpiPaid.textContent = String(ov.paid_shares);
        if (adminKpiPending) adminKpiPending.textContent = String(ov.pending_shares);
        if (adminKpiLogs) adminKpiLogs.textContent = String(ov.total_logs);
      }
      await Promise.all([loadAdminUsers(), loadAdminLogs(), loadAdminSplitwiseConnections()]);
    } catch {
      // Ignore transient admin load errors
    }
  }

  if (adminViewToggle) {
    adminViewToggle.addEventListener("click", () => {
      adminShowingWorkspace = !adminShowingWorkspace;
      if (adminDashboard) adminDashboard.classList.toggle("hidden", adminShowingWorkspace);
      if (appWorkspace) appWorkspace.classList.toggle("hidden", !adminShowingWorkspace);
      adminViewToggle.textContent = adminShowingWorkspace ? "Admin Dashboard" : "Customer Workspace";
      if (!adminShowingWorkspace) loadAdminDashboard();
    });
  }
  if (adminUserSearch) adminUserSearch.addEventListener("input", () => loadAdminUsers());
  if (adminLogsRefreshBtn) adminLogsRefreshBtn.addEventListener("click", () => loadAdminLogs());
  if (adminLogUserFilter) adminLogUserFilter.addEventListener("input", () => loadAdminLogs());
  if (adminLogBookingFilter) adminLogBookingFilter.addEventListener("input", () => loadAdminLogs());
  if (adminLogStatusFilter) adminLogStatusFilter.addEventListener("change", () => loadAdminLogs());

  function applyAuthUser(user) {
    currentUser = user || null;
    const signedIn = Boolean(currentUser);
    const isAdmin = Boolean(currentUser && currentUser.role === "admin");
    if (authPortal) authPortal.classList.toggle("hidden", signedIn);
    if (authChip) authChip.classList.toggle("hidden", !signedIn);
    if (notifWrap) notifWrap.classList.toggle("hidden", !signedIn);
    if (adminViewToggle) adminViewToggle.classList.toggle("hidden", !isAdmin);

    if (signedIn) {
      authUserLabel.textContent = currentUser.name || currentUser.email;
      adminShowingWorkspace = !isAdmin;
      if (adminDashboard) adminDashboard.classList.toggle("hidden", !isAdmin);
      if (appWorkspace) appWorkspace.classList.toggle("hidden", isAdmin);
      if (adminViewToggle && isAdmin) adminViewToggle.textContent = "Customer Workspace";
      if (notifPollTimer) clearInterval(notifPollTimer);
      fetchNotifications();
      notifPollTimer = setInterval(fetchNotifications, 5000);
    } else {
      authUserLabel.textContent = "";
      if (adminDashboard) adminDashboard.classList.add("hidden");
      if (appWorkspace) appWorkspace.classList.add("hidden");
      if (notifDrawer) notifDrawer.classList.add("hidden");
      if (notifPollTimer) {
        clearInterval(notifPollTimer);
        notifPollTimer = null;
      }
      stopPolling();
      activeBookingId = null;
      if (trackerContent) trackerContent.classList.add("hidden");
      if (trackerEmpty) trackerEmpty.classList.remove("hidden");
      if (nudgePanel) nudgePanel.classList.add("hidden");
    }
  }

  async function loadAuthenticatedWorkspace() {
    if (!currentUser) return;
    if (currentUser.role === "admin") {
      await loadAdminDashboard();
    }
    const pendingPreset = sessionStorage.getItem("transitsplit_pending_preset");
    if (pendingPreset) {
      sessionStorage.removeItem("transitsplit_pending_preset");
      applyPreset(pendingPreset);
    }
    const urlParams = new URLSearchParams(window.location.search);
    const initialBookingId = urlParams.get("booking_id");
    const paymentState = urlParams.get("payment");
    if (paymentState === "success") {
      if (typeof showToast === "function") showToast("Payment completed! Syncing settlement status...", "success");
      appendActivity("Returned from Stripe Checkout (payment=success).");
    } else if (paymentState === "cancelled") {
      if (typeof showToast === "function") showToast("Checkout cancelled. You can retry anytime.", "info");
    }
    if (paymentState || urlParams.has("session_id") || urlParams.has("share_id")) {
      const cleanUrl = new URL(window.location.href);
      cleanUrl.searchParams.delete("payment");
      cleanUrl.searchParams.delete("session_id");
      cleanUrl.searchParams.delete("share_id");
      window.history.replaceState({}, "", cleanUrl);
    }
    try {
      const bookings = await refreshBookingList(initialBookingId);
      const booking = bookings.find((item) => item.bookingid === initialBookingId) || bookings[0];
      if (!booking) return;
      previousShareStatuses = {};
      previousLocked = null;
      const loadedBooking = await fetchBooking(booking.bookingid);
      appendActivity(`Resumed tracking booking ${booking.bookingid}.`);
      if (!loadedBooking.locked) startPolling(booking.bookingid);
    } catch (err) {
      showTrackerError(err.message);
    }
  }

  async function refreshAuthState() {
    try {
      const resp = await fetch("/api/auth/me");
      const data = await resp.json();
      if (resp.ok && data.user) {
        applyAuthUser(data.user);
        await loadAuthenticatedWorkspace();
        return data.user;
      }
      const urlParams = new URLSearchParams(window.location.search);
      const paymentState = urlParams.get("payment");
      if (paymentState === "success" && authError) {
        authError.textContent = "Payment received! Thank you — the organizer has been notified.";
        authError.style.color = "var(--green, #16a34a)";
        authError.style.borderColor = "var(--green, #16a34a)";
        authError.classList.remove("hidden");
      }
    } catch {
      // Fall through to signed-out portal
    }
    applyAuthUser(null);
    return null;
  }

  async function runSettlementGuard(bookingId = null) {
    if (!currentUser || !guardPanel) return;
    try {
      const payload = bookingId
        ? { bookingid: bookingId }
        : {
            title: titleInput.value.trim(),
            totalamount: amountInput.value,
            currency: currencySelect.value,
            mode: selectedMode(),
            members: participants.map((m) => ({ name: m.name.trim(), weight: m.weight }))
          };
      const resp = await fetch("/api/agents/plan-settlement", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      if (!resp.ok) return;
      const data = await resp.json();
      guardPanel.classList.remove("hidden");
      guardSource.textContent = `mode: ${data.recommended_mode}`;
      guardRecommendations.textContent = (data.recommendations || []).join(" • ");
    } catch {
      // Non-blocking guidance
    }
  }

  if (tabLoginBtn) tabLoginBtn.addEventListener("click", () => setAuthMode("login"));
  if (tabRegisterBtn) tabRegisterBtn.addEventListener("click", () => setAuthMode("register"));

  if (authForm) {
    authForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      authError.classList.add("hidden");
      authSubmitBtn.disabled = true;
      try {
        const endpoint = authMode === "register" ? "/api/auth/register" : "/api/auth/login";
        const payload = authMode === "register"
          ? {
              name: authNameInput.value.trim(),
              email: authEmailInput.value.trim(),
              phone: authPhoneInput.value.trim(),
              password: authPasswordInput.value
            }
          : {
              email: authEmailInput.value.trim(),
              password: authPasswordInput.value
            };
        const resp = await fetch(endpoint, {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(payload)
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || "Authentication failed");
        applyAuthUser(data.user);
        authForm.reset();
        await loadAuthenticatedWorkspace();
      } catch (err) {
        authError.textContent = err.message;
        authError.classList.remove("hidden");
      } finally {
        authSubmitBtn.disabled = false;
      }
    });
  }

  if (authLogoutBtn) {
    authLogoutBtn.addEventListener("click", async () => {
      await fetch("/api/auth/logout", { method: "POST" });
      applyAuthUser(null);
      setAuthMode("login");
    });
  }

  const googleClientId = document.body.getAttribute("data-google-client-id") || "";
  if (googleClientId && googleSignInContainer) {
    window.addEventListener("load", () => {
      if (!window.google || !window.google.accounts || !window.google.accounts.id) return;
      window.google.accounts.id.initialize({
        client_id: googleClientId,
        callback: async (response) => {
          try {
            const resp = await fetch("/api/auth/google", {
              method: "POST",
              headers: { "Content-Type": "application/json" },
              body: JSON.stringify({ id_token: response.credential })
            });
            const data = await resp.json();
            if (!resp.ok) throw new Error(data.error || "Google Sign-In failed");
            applyAuthUser(data.user);
            await loadAuthenticatedWorkspace();
          } catch (err) {
            authError.textContent = err.message;
            authError.classList.remove("hidden");
          }
        }
      });
      window.google.accounts.id.renderButton(googleSignInContainer, { theme: "outline", size: "large" });
    });
  } else {
    const googlePlaceholderBtn = document.getElementById("googlePlaceholderBtn");
    if (googlePlaceholderBtn) {
      googlePlaceholderBtn.addEventListener("click", () => {
        if (authError) {
          authError.textContent = "Google Sign-In is ready once GOOGLE_CLIENT_ID is added to .env.";
          authError.classList.remove("hidden");
        }
      });
    }
  }

  if (aiParseBtn && aiPromptInput) {
    aiParseBtn.addEventListener("click", async () => {
      const prompt = aiPromptInput.value.trim();
      if (!prompt) {
        showFormError("Enter a short description for AI Quick-Fill first.");
        return;
      }
      clearFormError();
      aiParseBtn.disabled = true;
      aiParseBtn.textContent = "Parsing...";
      try {
        const resp = await fetch("/api/agents/parse-split", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ prompt })
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || "Could not parse prompt");

        titleInput.value = data.title || "Group Split";
        amountInput.value = data.amount || "100.00";
        if (data.currency) currencySelect.value = data.currency.toLowerCase();
        if (Array.isArray(data.participants) && data.participants.length > 0) {
          participants = data.participants.map((p) => ({
            name: p.name,
            email: p.email || "",
            weight: Number(p.weight) || 1
          }));
          const hasCustom = participants.some((m) => m.weight !== participants[0].weight);
          const hasEmails = participants.some((m) => Boolean(m.email));
          customWeightsToggle.checked = hasCustom;
          if (includeEmailsToggle && hasEmails) includeEmailsToggle.checked = true;
        }
        updateCurrencyAndModeUI();
        renderParticipants();
        await runSettlementGuard(null);
      } catch (err) {
        showFormError(err.message);
      } finally {
        aiParseBtn.disabled = false;
        aiParseBtn.textContent = "AI Quick-Fill";
      }
    });
  }

  if (nudgeBtn) {
    nudgeBtn.addEventListener("click", async () => {
      if (!activeBookingId) return;
      clearTrackerError();
      nudgeBtn.disabled = true;
      nudgeBtn.textContent = "Drafting...";
      try {
        const resp = await fetch(`/api/agents/nudge/${encodeURIComponent(activeBookingId)}`, {
          method: "POST"
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || "Failed to generate nudges");

        nudgePanel.classList.remove("hidden");
        nudgeSummary.textContent = data.summary || "";
        nudgeRecommendations.textContent = (data.recommendations || []).join(" • ");
        nudgeList.replaceChildren();

        for (const item of data.nudges || []) {
          const card = document.createElement("div");
          card.className = "nudge-card";

          const header = document.createElement("strong");
          header.textContent = `${item.name} (${item.amountformatted} — ${item.status})`;

          const msg = document.createElement("p");
          msg.textContent = item.message;

          const btnRow = document.createElement("div");
          btnRow.style.display = "flex";
          btnRow.style.alignItems = "center";
          btnRow.style.gap = "8px";
          btnRow.style.flexWrap = "wrap";

          const copyBtn = document.createElement("button");
          copyBtn.type = "button";
          copyBtn.className = "btn btn-secondary";
          copyBtn.textContent = "Copy Reminder";
          copyBtn.addEventListener("click", async () => {
            try {
              await navigator.clipboard.writeText(item.message);
              copyBtn.textContent = "Copied!";
              setTimeout(() => { copyBtn.textContent = "Copy Reminder"; }, 1400);
            } catch {
              window.prompt("Copy reminder:", item.message);
            }
          });

          const itemStatus = document.createElement("span");
          itemStatus.className = "reminder-status";
          itemStatus.setAttribute("aria-live", "polite");

          const sendBtn = document.createElement("button");
          sendBtn.type = "button";
          sendBtn.className = "btn btn-secondary";
          sendBtn.textContent = "Send Reminder";
          if (!item.has_email) {
            sendBtn.disabled = true;
            sendBtn.title = "Add an email on the share row first";
          } else {
            sendBtn.addEventListener("click", () => {
              sendShareReminder(item.shareid, item.name, item.email, itemStatus, sendBtn);
            });
          }

          btnRow.appendChild(copyBtn);
          btnRow.appendChild(sendBtn);
          btnRow.appendChild(itemStatus);

          card.appendChild(header);
          card.appendChild(msg);
          card.appendChild(btnRow);
          nudgeList.appendChild(card);
        }
        appendActivity("Settlement Concierge generated payment nudges.");
      } catch (err) {
        showTrackerError(err.message);
      } finally {
        nudgeBtn.disabled = false;
        nudgeBtn.textContent = "Generate AI Nudges";
      }
    });
  }

  if (remindAllBtn) {
    remindAllBtn.addEventListener("click", async () => {
      if (!activeBookingId) return;
      clearTrackerError();
      remindAllBtn.disabled = true;
      remindAllBtn.textContent = "Sending...";
      try {
        const resp = await fetch(`/api/bookings/${encodeURIComponent(activeBookingId)}/remind-all`, {
          method: "POST"
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || "Failed to send reminders");

        const count = (data.results || []).length;
        if (data.status === "fallback") {
          const firstMailto = (data.results || []).find((r) => r.mailto_url)?.mailto_url;
          if (firstMailto) window.location.href = firstMailto;
          if (remindAllStatus) remindAllStatus.textContent = `Draft opened (${count})`;
        } else if (remindAllStatus) {
          remindAllStatus.textContent = `Reminders sent (${count})`;
        }
        if (remindAllStatus) {
          remindAllStatus.classList.add("show");
          setTimeout(() => {
            remindAllStatus.classList.remove("show");
            if (activeBookingId) fetchBooking(activeBookingId).catch(() => {});
          }, 1800);
        }
        appendActivity(`Batch reminder processed for ${count} participant(s).`);
      } catch (err) {
        showTrackerError(err.message);
      } finally {
        remindAllBtn.disabled = false;
        remindAllBtn.textContent = "Send All Reminders";
      }
    });
  }

  function renderLandingPreview(key) {
    const preset = PRESETS[key];
    if (!preset || !landingPreviewRows) return;
    activeLandingPresetKey = key;
    document.querySelectorAll(".landing-preset").forEach((btn) => {
      btn.setAttribute("aria-pressed", String(btn.dataset.preset === key));
    });
    const totalMinor = toMinorUnits(preset.totalamount, preset.currency);
    const weights = preset.members.map((m) => Number(m.weight) || 1);
    const shares = computeExactShares(totalMinor, weights);
    if (landingPreviewAmount) {
      landingPreviewAmount.textContent = `${preset.totalamount} ${preset.currency.toUpperCase()}`;
    }
    landingPreviewRows.replaceChildren();
    preset.members.forEach((member, idx) => {
      const row = document.createElement("div");
      row.className = "preview-row mono tabular";
      const nameSpan = document.createElement("span");
      nameSpan.textContent = member.name;
      const amtSpan = document.createElement("span");
      amtSpan.textContent = `${formatMinorUnits(shares[idx] || 0, preset.currency)} (${shares[idx] || 0} cents)`;
      row.appendChild(nameSpan);
      row.appendChild(amtSpan);
      landingPreviewRows.appendChild(row);
    });
    if (landingPreviewTotal) {
      landingPreviewTotal.textContent = `${totalMinor.toLocaleString()} cents · 0 lost`;
    }
  }

  document.querySelectorAll(".landing-preset").forEach((btn) => {
    btn.addEventListener("click", () => renderLandingPreview(btn.dataset.preset));
  });
  if (landingUsePresetBtn) {
    landingUsePresetBtn.addEventListener("click", () => {
      sessionStorage.setItem("transitsplit_pending_preset", activeLandingPresetKey);
      if (authEmailInput) authEmailInput.focus();
    });
  }
  renderLandingPreview("usd3");

  // --- Splitwise Importer ---
  const swStatusText = document.getElementById("swStatusText");
  const swConnectBtn = document.getElementById("swConnectBtn");
  const swDisconnectBtn = document.getElementById("swDisconnectBtn");
  const swSyncBtn = document.getElementById("swSyncBtn");
  const swPortalLoginBtn = document.getElementById("swPortalLoginBtn");
  const swLoadBtn = document.getElementById("swLoadBtn");
  const swPickerRow = document.getElementById("swPickerRow");
  const swItemSelect = document.getElementById("swItemSelect");
  const swImportBtn = document.getElementById("swImportBtn");
  const swNote = document.getElementById("swNote");

  async function refreshSplitwiseStatus() {
    if (!currentUser || !swStatusText) return;
    try {
      const resp = await fetch("/api/splitwise/status");
      if (!resp.ok) return;
      const st = await resp.json();
      if (st.connected && st.profile) {
        const syncedCount = st.synced_items_count || 0;
        swStatusText.textContent = `Connected (${st.profile.name || st.profile.email}) · ${syncedCount} synced`;
        if (swConnectBtn) swConnectBtn.classList.add("hidden");
        if (swDisconnectBtn) swDisconnectBtn.classList.remove("hidden");
      } else {
        swStatusText.textContent = st.oauth_configured ? "Not connected" : "Demo fixtures ready";
        if (swConnectBtn) swConnectBtn.classList.remove("hidden");
        if (swDisconnectBtn) swDisconnectBtn.classList.add("hidden");
      }
    } catch {
      // Ignore transient status error
    }
  }

  if (swPortalLoginBtn) {
    swPortalLoginBtn.addEventListener("click", async () => {
      swPortalLoginBtn.disabled = true;
      try {
        const resp = await fetch("/api/splitwise/demo-login", { method: "POST" });
        const data = await resp.json();
        if (resp.ok && data.user) {
          currentUser = data.user;
          await onAuthenticated();
        }
      } finally {
        swPortalLoginBtn.disabled = false;
      }
    });
  }

  if (swSyncBtn) {
    swSyncBtn.addEventListener("click", async () => {
      swSyncBtn.disabled = true;
      const orig = swSyncBtn.textContent;
      swSyncBtn.textContent = "Syncing...";
      try {
        const resp = await fetch("/api/splitwise/sync", { method: "POST" });
        const data = await resp.json();
        if (resp.ok && swNote) {
          swNote.textContent = `Synced ${data.synced_new || 0} new (${data.total_synced || 0} total) from Splitwise.`;
          swNote.classList.remove("hidden");
        }
        await refreshSplitwiseStatus();
      } finally {
        swSyncBtn.disabled = false;
        swSyncBtn.textContent = orig;
      }
    });
  }

  if (swConnectBtn) {
    swConnectBtn.addEventListener("click", async () => {
      const resp = await fetch("/api/splitwise/auth/start");
      const data = await resp.json();
      if (data.auth_url) {
        window.location.href = data.auth_url;
      } else if (swNote) {
        swNote.textContent = data.message || "Demo mode active — click Load Groups & Expenses.";
        swNote.classList.remove("hidden");
      }
    });
  }

  if (swDisconnectBtn) {
    swDisconnectBtn.addEventListener("click", async () => {
      await fetch("/api/splitwise/disconnect", { method: "POST" });
      await refreshSplitwiseStatus();
    });
  }

  if (swLoadBtn && swItemSelect && swPickerRow) {
    swLoadBtn.addEventListener("click", async () => {
      swLoadBtn.disabled = true;
      try {
        const [gResp, eResp] = await Promise.all([
          fetch("/api/splitwise/groups"),
          fetch("/api/splitwise/expenses")
        ]);
        const gData = gResp.ok ? await gResp.json() : { groups: [] };
        const eData = eResp.ok ? await eResp.json() : { expenses: [] };
        swItemSelect.replaceChildren();
        for (const g of gData.groups || []) {
          const opt = document.createElement("option");
          opt.value = `group:${g.id}`;
          opt.textContent = `[Group] ${g.name} (${g.total_amount || ""} ${g.currency_code || ""})`;
          swItemSelect.appendChild(opt);
        }
        for (const e of eData.expenses || []) {
          const opt = document.createElement("option");
          opt.value = `expense:${e.id}`;
          opt.textContent = `[Expense] ${e.description} (${e.cost || ""} ${e.currency_code || ""})`;
          swItemSelect.appendChild(opt);
        }
        swPickerRow.classList.remove("hidden");
      } finally {
        swLoadBtn.disabled = false;
      }
    });
  }

  if (swImportBtn && swItemSelect) {
    swImportBtn.addEventListener("click", async () => {
      const val = swItemSelect.value;
      if (!val || !val.includes(":")) return;
      const [kind, id] = val.split(":", 2);
      swImportBtn.disabled = true;
      try {
        const resp = await fetch("/api/splitwise/import", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ kind, id })
        });
        const data = await resp.json();
        if (!resp.ok) throw new Error(data.error || "Import failed");
        titleInput.value = data.title || "Splitwise Import";
        amountInput.value = data.total_amount || "100.00";
        if (data.currency) currencySelect.value = data.currency.toLowerCase();
        if (Array.isArray(data.participants) && data.participants.length > 0) {
          participants = data.participants.map((p) => ({
            name: p.name,
            email: p.email || "",
            country_code: p.country_code || "+1",
            phone_number: p.phone_number || "",
            weight: Number(p.weight) || 1
          }));
          customWeightsToggle.checked = participants.some((m) => m.weight !== participants[0].weight);
        }
        if (swNote) {
          if (data.currency_note) {
            swNote.textContent = data.currency_note;
            swNote.classList.remove("hidden");
          } else {
            swNote.classList.add("hidden");
          }
        }
        updateCurrencyAndModeUI();
        renderParticipants();
      } catch (err) {
        showFormError(err.message);
      } finally {
        swImportBtn.disabled = false;
      }
    });
  }

  // --- Saved Group Rosters, Clone Next Leg & Accounting Exports ---
  const rosterSelect = document.getElementById("rosterSelect");
  const loadRosterBtn = document.getElementById("loadRosterBtn");
  const saveRosterBtn = document.getElementById("saveRosterBtn");
  const deleteRosterBtn = document.getElementById("deleteRosterBtn");
  const cloneSplitBtn = document.getElementById("cloneSplitBtn");
  const exportCsvBtn = document.getElementById("exportCsvBtn");
  const printReceiptBtn = document.getElementById("printReceiptBtn");
  let savedRostersCache = [];

  async function refreshRosters() {
    if (!currentUser || !rosterSelect) return;
    try {
      const resp = await fetch("/api/templates");
      if (!resp.ok) return;
      const data = await resp.json();
      savedRostersCache = data.templates || [];
      rosterSelect.replaceChildren();
      if (!savedRostersCache.length) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "No saved rosters yet";
        rosterSelect.appendChild(opt);
        return;
      }
      for (const tpl of savedRostersCache) {
        const opt = document.createElement("option");
        opt.value = String(tpl.id);
        opt.textContent = `${tpl.name} (${tpl.members.length} members · ${tpl.default_currency.toUpperCase()})`;
        rosterSelect.appendChild(opt);
      }
    } catch {
      // Ignore transient roster load errors
    }
  }

  if (loadRosterBtn && rosterSelect) {
    loadRosterBtn.addEventListener("click", () => {
      const id = Number(rosterSelect.value);
      const tpl = savedRostersCache.find((t) => t.id === id);
      if (!tpl) return;
      currencySelect.value = tpl.default_currency || "usd";
      participants = tpl.members.map((m) => ({
        name: m.name || "",
        email: m.email || "",
        country_code: m.country_code || "+1",
        phone_number: m.phone_number || "",
        weight: Number(m.weight) || 1
      }));
      customWeightsToggle.checked = participants.some((m) => m.weight !== participants[0].weight);
      updateCurrencyAndModeUI();
      renderParticipants();
      appendActivity(`Loaded saved roster "${tpl.name}".`);
    });
  }

  if (saveRosterBtn) {
    saveRosterBtn.addEventListener("click", async () => {
      clearFormError();
      const name = window.prompt("Name this group roster (e.g. Tokyo Crew, Q4 Offsite):", titleInput.value.trim() || "Travel Group");
      if (!name || !name.trim()) return;
      const resp = await fetch("/api/templates", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          name: name.trim(),
          default_currency: currencySelect.value,
          members: participants
        })
      });
      const data = await resp.json();
      if (!resp.ok) {
        showFormError(data.error || "Unable to save roster");
        return;
      }
      await refreshRosters();
      if (rosterSelect) rosterSelect.value = String(data.id);
      appendActivity(`Saved group roster "${data.name}".`);
    });
  }

  if (deleteRosterBtn && rosterSelect) {
    deleteRosterBtn.addEventListener("click", async () => {
      const id = Number(rosterSelect.value);
      if (!id) return;
      if (!window.confirm("Delete this saved group roster?")) return;
      const resp = await fetch(`/api/templates/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (resp.ok) {
        await refreshRosters();
        appendActivity("Deleted saved group roster.");
      }
    });
  }

  if (cloneSplitBtn) {
    cloneSplitBtn.addEventListener("click", () => {
      if (!activeBookingData) return;
      editingBookingId = null;
      if (cancelEditBtn) cancelEditBtn.classList.add("hidden");
      titleInput.value = `${activeBookingData.title} — Next Leg`;
      currencySelect.value = activeBookingData.currency || "usd";
      participants = (activeBookingData.shares || []).map((s) => ({
        name: s.name || "",
        email: s.email || "",
        country_code: s.country_code || "+1",
        phone_number: s.phone_number || "",
        weight: Number(s.weight) || 1
      }));
      customWeightsToggle.checked = participants.some((m) => m.weight !== participants[0].weight);
      updateCurrencyAndModeUI();
      renderParticipants();
      document.getElementById("stage-01")?.scrollIntoView({ behavior: "smooth" });
      appendActivity(`Cloned group roster from ${activeBookingData.bookingid} for next leg.`);
    });
  }

  if (exportCsvBtn) {
    exportCsvBtn.addEventListener("click", () => {
      if (!activeBookingId) return;
      window.location.href = `/api/bookings/${encodeURIComponent(activeBookingId)}/export`;
    });
  }

  if (printReceiptBtn) {
    printReceiptBtn.addEventListener("click", () => {
      if (!activeBookingId) return;
      window.open(`/api/bookings/${encodeURIComponent(activeBookingId)}/receipt`, "_blank", "noopener");
    });
  }

  refreshAuthState().then(() => {
    refreshSplitwiseStatus();
    refreshRosters();
  });
  checkHealth();

  // Initial render of Stage 01 configurator
  updateCurrencyAndModeUI();
  renderParticipants();
})();
