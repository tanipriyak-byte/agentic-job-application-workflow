(() => {
  const state = {
    resumeSkills: [],
    resumeQuery: "",
    activeSessionId: null,
    eventSource: null,
    profileFlat: {},
    pendingFields: []
  };

  function esc(str) {
    return String(str ?? "")
      .replaceAll("&", "&amp;")
      .replaceAll("<", "&lt;")
      .replaceAll(">", "&gt;")
      .replaceAll('"', "&quot;")
      .replaceAll("'", "&#39;");
  }

  // Tab switching
  document.querySelectorAll(".tab-btn").forEach(btn => {
    btn.addEventListener("click", () => {
      document.querySelectorAll(".tab-btn").forEach(b => b.classList.remove("active"));
      document.querySelectorAll(".tab-panel").forEach(p => p.classList.remove("active"));
      btn.classList.add("active");
      document.getElementById(btn.dataset.tab).classList.add("active");
      if (btn.dataset.tab === "profile-tab") loadProfile();
      if (btn.dataset.tab === "settings-tab") loadConfigAndMcp();
      if (btn.dataset.tab === "history-tab") loadHistory();
    });
  });

  let bannerDismissed = false;

  // Click status pill to jump to Knobs & MCP Config
  document.getElementById("ollama-status-pill").addEventListener("click", () => {
    document.querySelector('.tab-btn[data-tab="settings-tab"]').click();
  });

  document.getElementById("dismiss-or-banner-btn").addEventListener("click", () => {
    bannerDismissed = true;
    document.getElementById("quick-openrouter-banner").style.display = "none";
  });

  async function saveAndActivateOpenRouterKey(apiKey) {
    const res = await fetch("/api/secrets/openrouter", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ api_key: apiKey })
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || "Failed to save key.");

    await fetch("/api/config", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ llm: { provider: "openrouter" } })
    });
    const provSel = document.getElementById("cfg-llm-provider");
    if (provSel) provSel.value = "openrouter";
    return data;
  }

  document.getElementById("quick-or-save-btn").addEventListener("click", async () => {
    const input = document.getElementById("quick-or-key-input");
    const apiKey = input.value.trim();
    if (!apiKey) return alert("Enter an OpenRouter API key first.");
    try {
      const data = await saveAndActivateOpenRouterKey(apiKey);
      input.value = "";
      document.getElementById("quick-openrouter-banner").style.display = "none";
      await refreshHealth();
      alert("OpenRouter activated.");
    } catch (err) {
      alert(err.message);
    }
  });

  async function refreshHealth() {
    const dot = document.getElementById("ollama-dot");
    const txt = document.getElementById("ollama-status-text");
    const banner = document.getElementById("quick-openrouter-banner");
    try {
      const res = await fetch("/api/health");
      const data = await res.json();
      const provider = data.llm_provider || "ollama";
      const ol = data.ollama || {};
      const orInfo = data.openrouter || {};
      const hw = data.hardware_profile || {};
      const bannerTitle = document.getElementById("quick-or-banner-title");
      if (provider === "openrouter") {
        dot.className = orInfo.has_key ? "dot ok" : "dot err";
        txt.textContent = orInfo.has_key
          ? `OpenRouter: ${hw.active_model}`
          : `OpenRouter: Missing API Key`;
        if (orInfo.has_key) {
          if (banner) banner.style.display = "none";
        } else {
          if (bannerTitle) bannerTitle.textContent = "OpenRouter is selected — Enter your OpenRouter API key below to start (or switch to Ollama in Knobs & MCP Config)";
          if (banner && !bannerDismissed) banner.style.display = "block";
        }
      } else if (ol.connected && ol.model_installed) {
        dot.className = "dot ok";
        txt.textContent = `Ollama: ${hw.active_model} | ctx ${hw.num_ctx}`;
        if (banner) banner.style.display = "none";
      } else if (ol.connected && !ol.model_installed) {
        dot.className = "dot";
        txt.textContent = `Ollama: '${hw.active_model}' not pulled — Click to use OpenRouter`;
        if (bannerTitle) bannerTitle.textContent = `Ollama model '${hw.active_model}' is not pulled yet — Enter OpenRouter key to start immediately`;
        if (banner && !bannerDismissed) banner.style.display = "block";
      } else {
        dot.className = "dot err";
        txt.textContent = `Ollama Offline — Click to use OpenRouter`;
        if (bannerTitle) bannerTitle.textContent = `Local Ollama is not running — Enter OpenRouter key to start immediately`;
        if (banner && !bannerDismissed) banner.style.display = "block";
      }
      const dl = document.getElementById("installed-models-list");
      if (dl && Array.isArray(ol.installed_models)) {
        dl.innerHTML = ol.installed_models.map(m => `<option value="${esc(m)}"></option>`).join("");
      }
    } catch {
      dot.className = "dot err";
      txt.textContent = "Backend unreachable";
    }
  }

  // Resume extraction
  document.getElementById("extract-resume-btn").addEventListener("click", async () => {
    const fileInput = document.getElementById("resume-file");
    const file = fileInput.files[0];
    if (!file) {
      alert("Please choose a PDF, DOCX, or TXT resume file first.");
      return;
    }
    const btn = document.getElementById("extract-resume-btn");
    btn.disabled = true;
    btn.textContent = "Extracting...";
    try {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("manual_keywords", document.getElementById("keywords-input").value.trim());
      fd.append("save_as_default_resume", "true");
      const res = await fetch("/api/resume/parse", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Resume parsing failed");

      state.resumeSkills = data.skills || [];
      state.resumeQuery = data.resume_search_query || "";
      document.getElementById("resume-analysis-box").style.display = "block";
      document.getElementById("resume-llm-badge").textContent = data.llm_used
        ? "Ollama Extracted"
        : "Heuristic Fallback (Ollama offline)";
      document.getElementById("resume-roles").textContent = (data.target_roles || []).join(", ") || "—";
      document.getElementById("resume-query").textContent = data.combined_search_query || "";
      document.getElementById("resume-skills-chips").innerHTML = state.resumeSkills
        .map(s => `<span class="chip blue">${esc(s)}</span>`)
        .join("");

      if (!document.getElementById("keywords-input").value.trim() && data.combined_search_query) {
        document.getElementById("keywords-input").value = data.combined_search_query;
      }
    } catch (err) {
      alert(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Extract Skills";
    }
  });

  // LinkedIn Job Search via MCP
  document.getElementById("search-jobs-btn").addEventListener("click", async () => {
    const keywords = document.getElementById("keywords-input").value.trim();
    if (!keywords && !state.resumeQuery && !state.resumeSkills.length) {
      alert("Enter job keywords or extract keywords from a resume first.");
      return;
    }
    const btn = document.getElementById("search-jobs-btn");
    const list = document.getElementById("jobs-list");
    const meta = document.getElementById("search-meta");
    btn.disabled = true;
    btn.textContent = "Searching LinkedIn MCP...";
    list.innerHTML = `<div class="card muted">Querying LinkedIn Job Search MCP and resolving external career portal URLs...</div>`;

    try {
      const payload = {
        keywords,
        resume_skills: state.resumeSkills,
        resume_query: state.resumeQuery,
        location: document.getElementById("location-input").value.trim() || "Remote",
        limit: Number(document.getElementById("limit-input").value) || 15,
        hours_old: Number(document.getElementById("hours-select").value) || 0,
        exclude_easy_apply: document.getElementById("exclude-easy-apply").checked,
        remote_only: document.getElementById("remote-only").checked
      };
      const res = await fetch("/api/jobs/search", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload)
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Search failed");

      const jobs = data.jobs || [];
      meta.textContent = `Query: "${data.query_used}" • Returned ${jobs.length} jobs (scanned ${data.scanned ?? jobs.length})`;
      if (data.warning) {
        meta.textContent += ` • ${data.warning}`;
      }
      if (data.error) {
        meta.textContent += ` • Error: ${data.error}`;
      }
      if (!jobs.length) {
        list.innerHTML = `<div class="card muted">No external career portal jobs matched. Try broader keywords, a larger time window, or test with the built-in 3-page demo portal above.</div>`;
        return;
      }

      list.innerHTML = jobs.map((job, idx) => {
        const applyUrl = job.apply_url || "";
        const targetUrl = applyUrl || job.linkedin_url || "";
        let domain = "";
        try { domain = applyUrl ? new URL(applyUrl).hostname : ""; } catch {}
        const skillsHtml = (job.matched_skills || [])
          .map(s => `<span class="chip green">${esc(s)}</span>`)
          .join("");
        const portalBadge = job.is_easy_apply
          ? `<span class="chip amber">LinkedIn Easy Apply (Blocked)</span>`
          : domain
            ? `<span class="chip blue">External Portal: ${esc(domain)}</span>`
            : `<span class="chip blue">External Portal (Opens via LinkedIn)</span>`;

        return `
          <div class="job-card">
            <div style="flex:1;">
              <h3 class="job-title">${esc(job.title)}</h3>
              <div class="job-meta">${esc(job.company)} • ${esc(job.location)} ${job.posted_at ? "• " + esc(job.posted_at) : ""}</div>
              <div class="row" style="margin-bottom:8px;">
                ${portalBadge}
                ${skillsHtml}
              </div>
              <div class="muted" style="font-size:0.8rem; word-break: break-all;">
                ${applyUrl ? `Portal URL: <a href="${esc(applyUrl)}" target="_blank" rel="noopener">${esc(applyUrl)}</a>` : "External career portal will open when clicking Apply"}
                ${job.linkedin_url ? ` • <a href="${esc(job.linkedin_url)}" target="_blank" rel="noopener">LinkedIn Listing</a>` : ""}
              </div>
            </div>
            <div class="job-actions">
              <button class="btn btn-primary apply-job-btn" data-idx="${idx}" ${(!targetUrl || job.is_easy_apply) ? "disabled" : ""}>
                Apply
              </button>
            </div>
          </div>
        `;
      }).join("");

      document.querySelectorAll(".apply-job-btn").forEach(b => {
        b.addEventListener("click", () => {
          const job = jobs[Number(b.dataset.idx)];
          const urlToOpen = job.apply_url || job.linkedin_url;
          startApplySession(job.title, job.company, urlToOpen, job.linkedin_url, Boolean(job.is_easy_apply));
        });
      });
    } catch (err) {
      list.innerHTML = `<div class="card" style="border-color: var(--red);">Error: ${esc(err.message)}</div>`;
    } finally {
      btn.disabled = false;
      btn.textContent = "Search LinkedIn Jobs";
    }
  });

  // Smart Resume Autofill (independent of LinkedIn Search)
  async function refreshSmartResumeStatus() {
    try {
      const res = await fetch("/api/smart-resume");
      const data = await res.json();
      const chip = document.getElementById("smart-resume-status-chip");
      const toggle = document.getElementById("smart-fill-toggle");
      const clearBtn = document.getElementById("clear-smart-resume-btn");
      if (toggle) toggle.checked = Boolean(data.enabled);
      if (data.has_resume) {
        chip.className = data.enabled ? "chip green" : "chip blue";
        chip.textContent = `${data.filename} (${data.chunk_count} sections indexed)`;
        if (clearBtn) clearBtn.style.display = "inline-flex";
      } else {
        chip.className = "chip";
        chip.textContent = "No smart resume uploaded (JSON mode active)";
        if (clearBtn) clearBtn.style.display = "none";
      }
    } catch {}
  }

  document.getElementById("upload-smart-resume-btn").addEventListener("click", async () => {
    const fileInput = document.getElementById("smart-resume-file");
    const file = fileInput.files[0];
    if (!file) return alert("Choose a PDF, DOCX, or TXT resume file first.");
    const btn = document.getElementById("upload-smart-resume-btn");
    btn.disabled = true;
    btn.textContent = "Indexing...";
    try {
      const fd = new FormData();
      fd.append("file", file);
      fd.append("enable_smart_fill", "true");
      fd.append("save_as_default_resume_file", "true");
      const res = await fetch("/api/smart-resume/upload", { method: "POST", body: fd });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Upload failed");
      await refreshSmartResumeStatus();
      alert(`Smart Fill Resume indexed: ${data.filename} (${data.chunk_count} sections).`);
    } catch (err) {
      alert(err.message);
    } finally {
      btn.disabled = false;
      btn.textContent = "Upload for Smart Fill";
    }
  });

  document.getElementById("smart-fill-toggle").addEventListener("change", async (e) => {
    await fetch("/api/config", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ agent: { smart_fill_from_resume: e.target.checked } })
    });
    refreshSmartResumeStatus();
  });

  document.getElementById("clear-smart-resume-btn").addEventListener("click", async () => {
    await fetch("/api/smart-resume", { method: "DELETE" });
    document.getElementById("smart-resume-file").value = "";
    refreshSmartResumeStatus();
  });

  // One-time browser login session
  document.getElementById("browser-login-btn").addEventListener("click", async () => {
    const btn = document.getElementById("browser-login-btn");
    const doneBtn = document.getElementById("browser-login-done-btn");
    btn.disabled = true;
    btn.textContent = "Opening Login Browser...";
    try {
      const res = await fetch("/api/browser/login/start", { method: "POST" });
      if (res.ok) {
        btn.style.display = "none";
        doneBtn.style.display = "inline-flex";
        alert("Chrome opened with persistent profile 'data/playwright_profile' (Gmail + LinkedIn tabs). Sign in once, then click 'Save & Close Login Browser' so cookies persist on disk.");
      }
    } finally {
      btn.disabled = false;
      btn.textContent = "One-Time Browser Login (Gmail & LinkedIn)";
    }
  });

  document.getElementById("browser-login-done-btn").addEventListener("click", async () => {
    const btn = document.getElementById("browser-login-btn");
    const doneBtn = document.getElementById("browser-login-done-btn");
    doneBtn.disabled = true;
    try {
      await fetch("/api/browser/login/stop", { method: "POST" });
      doneBtn.style.display = "none";
      btn.style.display = "inline-flex";
    } finally {
      doneBtn.disabled = false;
    }
  });

  // Direct URL & Demo Portal
  document.getElementById("test-demo-btn").addEventListener("click", () => {
    const demoUrl = `${window.location.origin}/demo-portal`;
    document.getElementById("direct-url-input").value = demoUrl;
    document.getElementById("direct-company-input").value = "Acme Robotics (Demo)";
    startApplySession("Software Engineer, AI Systems", "Acme Robotics Inc.", demoUrl, "", false);
  });

  document.getElementById("direct-apply-btn").addEventListener("click", () => {
    const url = document.getElementById("direct-url-input").value.trim();
    const company = document.getElementById("direct-company-input").value.trim() || "External Company";
    if (!url) {
      alert("Paste an external career portal URL first.");
      return;
    }
    startApplySession("Target Role", company, url, "", false);
  });

  // Agent Drawer & SSE
  function setDrawerSpinner(active, text) {
    const bar = document.getElementById("drawer-spinner-bar");
    const txt = document.getElementById("drawer-spinner-text");
    if (!bar) return;
    bar.classList.toggle("active", Boolean(active));
    if (text && txt) txt.textContent = text;
  }

  function openDrawer(title, sub, url) {
    document.getElementById("drawer-title").textContent = title;
    document.getElementById("drawer-sub").textContent = sub;
    document.getElementById("drawer-portal-link").href = url;
    document.getElementById("agent-log").innerHTML = "";
    document.getElementById("hitl-fields-box").style.display = "none";
    document.getElementById("hitl-approval-box").style.display = "none";
    setDrawerSpinner(true, "Launching Playwright MCP browser...");
    document.getElementById("agent-drawer").classList.add("open");
  }

  document.getElementById("close-drawer-btn").addEventListener("click", () => {
    document.getElementById("agent-drawer").classList.remove("open");
  });

  function appendLog(type, message) {
    const box = document.getElementById("agent-log");
    const cls = type === "error" ? "log-line err" : (type === "submitted" || type === "field_saved_and_filled") ? "log-line ok" : "log-line";
    const line = document.createElement("div");
    line.className = cls;
    line.innerHTML = `<strong>[${esc(type)}]</strong> ${esc(message)}`;
    box.appendChild(line);
    box.scrollTop = box.scrollHeight;
  }

  async function startApplySession(jobTitle, company, applyUrl, linkedinUrl, isEasyApply) {
    openDrawer(`${jobTitle}`, `${company}`, applyUrl);
    appendLog("system", `Starting Playwright MCP agent for ${applyUrl}...`);

    try {
      const res = await fetch("/api/apply/start", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          job_title: jobTitle,
          company,
          apply_url: applyUrl,
          linkedin_url: linkedinUrl || "",
          is_easy_apply: isEasyApply
        })
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data.detail || "Failed to start apply session");

      state.activeSessionId = data.session_id;
      if (state.eventSource) state.eventSource.close();

      const es = new EventSource(`/api/apply/${data.session_id}/events`);
      state.eventSource = es;
      es.onmessage = ev => {
        const msg = JSON.parse(ev.data);
        if (msg.type === "ping") return;

        document.getElementById("drawer-status-chip").textContent = msg.status || "running";
        document.getElementById("drawer-page-label").textContent = `Page ${msg.page || 0}`;
        const isBusy = msg.status === "starting" || msg.status === "running";
        if (isBusy) {
          setDrawerSpinner(true, msg.message || "Processing...");
        } else {
          setDrawerSpinner(false);
        }
        appendLog(msg.type, msg.message);

        if (msg.type === "fields_required") {
          renderMissingFieldsPrompt(
            msg.data.fields || [],
            Boolean(msg.data && msg.data.is_auth_prompt),
            msg.data ? msg.data.is_signin_wall : true,
            Boolean(msg.data && msg.data.is_gate_prompt)
          );
        } else if (msg.type === "approval_required") {
          renderApprovalBox(msg.data || {});
        } else if (msg.type === "submitted" || msg.type === "cancelled" || msg.type === "error") {
          if (msg.data && msg.data.screenshot_b64) {
            const img = document.getElementById("approval-screenshot");
            img.src = `data:image/png;base64,${msg.data.screenshot_b64}`;
            img.style.display = "block";
          }
          es.close();
        }
      };
    } catch (err) {
      setDrawerSpinner(false);
      appendLog("error", err.message);
    }
  }

  function renderMissingFieldsPrompt(fields, isAuthPrompt = false, isSigninWall = true, isGatePrompt = false) {
    state.pendingFields = fields;
    const titleEl = document.getElementById("hitl-fields-title");
    const descEl = document.getElementById("hitl-fields-desc");
    const submitBtn = document.getElementById("submit-hitl-fields-btn");
    const cancelBtn = document.getElementById("cancel-hitl-fields-btn");
    if (isAuthPrompt || isGatePrompt) {
      if (isGatePrompt) {
        titleEl.textContent = "Security Gate / Action Needed in Browser";
        descEl.textContent = "Complete the verification or action directly in the open Chrome window (or paste a direct URL below), then click Continue.";
      } else if (isSigninWall) {
        titleEl.textContent = "One-Time LinkedIn Sign-In Needed";
        descEl.textContent = "Your login is saved permanently in data/playwright_profile. Sign in inside the Chrome window and click Continue, or paste the external career portal URL below.";
      } else {
        titleEl.textContent = "External Career Portal Tab Needed";
        descEl.textContent = "You are signed in, but LinkedIn did not open a new tab automatically. Click the blue Apply button in Chrome (or paste the portal URL below) and click Continue.";
      }
      submitBtn.textContent = "Continue";
      if (cancelBtn) cancelBtn.style.display = "inline-flex";
    } else {
      titleEl.textContent = "Missing Personal Details Needed";
      descEl.innerHTML = "No match was found in <code>personal_info.json</code>. Enter values below — they will be saved to your JSON profile automatically for future applications.";
      submitBtn.textContent = "Save to JSON & Continue";
      if (cancelBtn) cancelBtn.style.display = "none";
    }
    const container = document.getElementById("hitl-fields-form");
    container.innerHTML = fields.map(f => {
      const opts = f.options || [];
      let inputHtml;
      if (!isAuthPrompt && !isGatePrompt && f.role === "file_upload") {
        inputHtml = `
          <div class="row" style="gap:8px; align-items:center;">
            <input type="file" class="hitl-file-picker" data-ref="${esc(f.ref)}" accept=".pdf,.docx,.txt,.md" style="flex:1;" />
          </div>
          <input type="text" class="hitl-val" data-ref="${esc(f.ref)}" placeholder="Upload a file above or paste local file path (e.g. C:\\...\\resume.pdf)" style="margin-top:6px;" />
        `;
      } else if (!isAuthPrompt && !isGatePrompt && f.role === "checkbox_group" && opts.length) {
        inputHtml = `
          <div class="hitl-multi-group" data-ref="${esc(f.ref)}" style="display:flex; flex-direction:column; gap:6px; padding:8px; border:1px solid var(--border); border-radius:8px; background:var(--bg); max-height:190px; overflow-y:auto;">
            ${opts.map((o, idx) => `
              <label class="checkbox-row" style="font-size:0.84rem;">
                <input type="checkbox" class="hitl-multi-opt" data-ref="${esc(f.ref)}" value="${esc(o)}" id="mopt-${esc(f.ref)}-${idx}" />
                <span>${esc(o)}</span>
              </label>
            `).join("")}
          </div>
        `;
      } else if (opts.length) {
        inputHtml = `<select class="hitl-val" data-ref="${esc(f.ref)}">
             <option value="">-- Select --</option>
             ${opts.map(o => `<option value="${esc(o)}">${esc(o)}</option>`).join("")}
           </select>`;
      } else if (!isAuthPrompt && !isGatePrompt && (f.role === "checkbox" || f.role === "switch")) {
        inputHtml = `<select class="hitl-val" data-ref="${esc(f.ref)}">
             <option value="">-- Choose Yes / No --</option>
             <option value="Yes">Yes (Check box)</option>
             <option value="No">No (Leave unchecked)</option>
           </select>`;
      } else {
        inputHtml = `<input type="text" class="hitl-val" data-ref="${esc(f.ref)}" placeholder="${(isAuthPrompt || isGatePrompt) ? "Leave blank to continue, or paste https://..." : "Enter value for " + esc(f.label)}" />`;
      }

      const keyRowHtml = isAuthPrompt ? "" : `
          <div style="margin-top:5px;">
            <label class="field-lbl">Save under JSON key:</label>
            <input type="text" class="hitl-key" data-ref="${esc(f.ref)}" value="${esc(f.suggested_key)}" />
          </div>`;

      // Avoid double asterisk if label already ends with * or ✱
      const hasStar = /[*✱﹡＊]\s*$/.test(String(f.label || ""));
      const starHtml = (f.required && !hasStar) ? " *" : "";

      return `
        <div style="margin-bottom: 10px; padding-bottom: 10px; border-bottom: 1px solid var(--border);">
          <div class="row between" style="margin-bottom:4px;">
            <label style="font-size:0.86rem; font-weight:600;">${esc(f.label)}${starHtml}</label>
            ${isAuthPrompt ? "" : `<label class="checkbox-row" style="font-size:0.78rem;"><input type="checkbox" class="hitl-skip" data-ref="${esc(f.ref)}" /> Skip</label>`}
          </div>
          ${inputHtml}
          ${keyRowHtml}
        </div>
      `;
    }).join("");

    // Wire file pickers to upload immediately and populate the local file path input
    container.querySelectorAll(".hitl-file-picker").forEach(picker => {
      picker.addEventListener("change", async () => {
        const file = picker.files[0];
        if (!file) return;
        const ref = picker.dataset.ref;
        const valInput = container.querySelector(`.hitl-val[data-ref="${CSS.escape(ref)}"]`);
        const fd = new FormData();
        fd.append("file", file);
        try {
          const res = await fetch("/api/uploads/file", { method: "POST", body: fd });
          const data = await res.json();
          if (res.ok && data.path && valInput) {
            valInput.value = data.path;
          } else {
            alert(data.detail || "File upload failed.");
          }
        } catch (err) {
          alert("Upload error: " + err.message);
        }
      });
    });

    document.getElementById("hitl-fields-box").style.display = "block";
  }

  document.getElementById("cancel-hitl-fields-btn").addEventListener("click", async () => {
    if (!state.activeSessionId) return;
    const answers = {};
    for (const f of state.pendingFields) {
      answers[f.ref] = { cancel: true, skip: true, value: "", key: "" };
    }
    const res = await fetch(`/api/apply/${state.activeSessionId}/fields`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ answers })
    });
    if (res.ok) {
      document.getElementById("hitl-fields-box").style.display = "none";
      appendLog("human", "Cancelled agent at manual gate.");
    }
  });

  document.getElementById("submit-hitl-fields-btn").addEventListener("click", async () => {
    if (!state.activeSessionId) return;
    const answers = {};
    for (const f of state.pendingFields) {
      const keyEl = document.querySelector(`.hitl-key[data-ref="${CSS.escape(f.ref)}"]`);
      const skipEl = document.querySelector(`.hitl-skip[data-ref="${CSS.escape(f.ref)}"]`);
      let val = "";
      if (f.role === "checkbox_group") {
        const checked = Array.from(
          document.querySelectorAll(`.hitl-multi-opt[data-ref="${CSS.escape(f.ref)}"]:checked`)
        ).map(el => el.value);
        val = checked.join(" || ");
      } else {
        const valEl = document.querySelector(`.hitl-val[data-ref="${CSS.escape(f.ref)}"]`);
        val = valEl ? valEl.value : "";
      }
      answers[f.ref] = {
        value: val,
        key: keyEl ? keyEl.value : f.suggested_key,
        skip: skipEl ? skipEl.checked : false
      };
    }
    const res = await fetch(`/api/apply/${state.activeSessionId}/fields`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ answers })
    });
    if (res.ok) {
      document.getElementById("hitl-fields-box").style.display = "none";
      setDrawerSpinner(true, "Applying your answers & continuing...");
      appendLog("human", "Submitted missing field values & updated personal_info.json.");
    }
  });

  function renderApprovalBox(data) {
    const summaryEl = document.getElementById("approval-summary");
    const log = data.filled_log || [];
    summaryEl.innerHTML = log.length
      ? log.map(item => `<div>Page ${item.page}: <strong>${esc(item.label)}</strong> = <code>${esc(item.value)}</code></div>`).join("")
      : `<div class="muted">No fields were modified on this portal.</div>`;
    const img = document.getElementById("approval-screenshot");
    if (data.screenshot_b64) {
      img.src = `data:image/png;base64,${data.screenshot_b64}`;
      img.style.display = "block";
    } else {
      img.style.display = "none";
    }
    document.getElementById("approve-submit-btn").textContent = `Approve & ${data.submit_label || "Submit"}`;
    document.getElementById("hitl-approval-box").style.display = "block";
  }

  async function sendApproval(decision) {
    if (!state.activeSessionId) return;
    if (decision === "approve") {
      setDrawerSpinner(true, "Submitting application...");
    }
    await fetch(`/api/apply/${state.activeSessionId}/approve`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ decision })
    });
    document.getElementById("hitl-approval-box").style.display = "none";
  }

  document.getElementById("approve-submit-btn").addEventListener("click", () => sendApproval("approve"));
  document.getElementById("cancel-submit-btn").addEventListener("click", () => sendApproval("cancel"));

  // Personal Info JSON tab
  async function loadProfile() {
    const res = await fetch("/api/profile");
    const data = await res.json();
    state.profileFlat = data.flat || {};
    document.getElementById("raw-profile-json").value = JSON.stringify(data.profile || {}, null, 2);
    renderProfileTable();
  }

  function renderProfileTable() {
    const filter = (document.getElementById("profile-filter").value || "").toLowerCase();
    const tbody = document.getElementById("profile-tbody");
    const entries = Object.entries(state.profileFlat).filter(
      ([k, v]) => !filter || k.toLowerCase().includes(filter) || String(v).toLowerCase().includes(filter)
    );
    tbody.innerHTML = entries.map(([k, v]) => `
      <tr>
        <td><code>${esc(k)}</code></td>
        <td><input type="text" class="prof-edit-val" data-key="${esc(k)}" value="${esc(v)}" /></td>
        <td>
          <div class="row">
            <button class="btn btn-sm prof-save-btn" data-key="${esc(k)}" type="button">Save</button>
            <button class="btn btn-sm btn-danger prof-del-btn" data-key="${esc(k)}" type="button">Del</button>
          </div>
        </td>
      </tr>
    `).join("");

    document.querySelectorAll(".prof-save-btn").forEach(btn => {
      btn.addEventListener("click", async () => {
        const key = btn.dataset.key;
        const val = document.querySelector(`.prof-edit-val[data-key="${CSS.escape(key)}"]`).value;
        await fetch("/api/profile/field", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ key, value: val })
        });
        loadProfile();
      });
    });

    document.querySelectorAll(".prof-del-btn").forEach(btn => {
      btn.addEventListener("click", async () => {
        await fetch(`/api/profile/field?key=${encodeURIComponent(btn.dataset.key)}`, { method: "DELETE" });
        loadProfile();
      });
    });
  }

  document.getElementById("profile-filter").addEventListener("input", renderProfileTable);
  document.getElementById("reload-profile-btn").addEventListener("click", loadProfile);

  document.getElementById("add-field-btn").addEventListener("click", async () => {
    const key = document.getElementById("new-field-key").value.trim();
    const val = document.getElementById("new-field-val").value.trim();
    if (!key) return alert("Enter a field key.");
    const res = await fetch("/api/profile/field", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ key, value: val })
    });
    if (res.ok) {
      document.getElementById("new-field-key").value = "";
      document.getElementById("new-field-val").value = "";
      loadProfile();
    }
  });

  document.getElementById("save-raw-profile-btn").addEventListener("click", async () => {
    try {
      const parsed = JSON.parse(document.getElementById("raw-profile-json").value);
      const res = await fetch("/api/profile", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(parsed)
      });
      if (!res.ok) throw new Error("Failed to save profile JSON");
      loadProfile();
      alert("Saved personal_info.json!");
    } catch (err) {
      alert("Invalid JSON: " + err.message);
    }
  });

  // Settings & MCP tab
  async function refreshOpenRouterKeyStatus() {
    const res = await fetch("/api/secrets/openrouter");
    const data = await res.json();
    const statusEl = document.getElementById("openrouter-key-status");
    const chip = document.getElementById("openrouter-masked-chip");
    if (data.has_key) {
      statusEl.textContent = "OpenRouter API key is active (hidden). Enter a key below to override with your own.";
      chip.textContent = "Configured (hidden)";
      chip.style.display = "inline-block";
    } else {
      statusEl.textContent = "No OpenRouter key saved yet (can also use OPENROUTER_API_KEY env var).";
      chip.style.display = "none";
    }
  }

  async function loadConfigAndMcp() {
    const [cfgRes, mcpRes] = await Promise.all([
      fetch("/api/config"),
      fetch("/api/mcp-servers"),
      refreshOpenRouterKeyStatus()
    ]);
    const cfg = await cfgRes.json();
    const mcp = await mcpRes.json();

    document.getElementById("cfg-llm-provider").value = (cfg.llm && cfg.llm.provider) || "ollama";
    document.getElementById("cfg-or-model").value = (cfg.openrouter && cfg.openrouter.model) || "qwen/qwen3.8-flash";
    document.getElementById("cfg-or-max-tokens").value = (cfg.openrouter && cfg.openrouter.max_tokens) || 1500;

    document.getElementById("cfg-ollama-url").value = cfg.ollama.base_url;
    document.getElementById("cfg-ollama-model").value = cfg.ollama.model;
    document.getElementById("cfg-num-ctx").value = cfg.ollama.num_ctx;
    document.getElementById("cfg-temperature").value = cfg.ollama.temperature;
    document.getElementById("cfg-num-predict").value = cfg.ollama.num_predict;
    document.getElementById("cfg-keep-alive").value = cfg.ollama.keep_alive;

    document.getElementById("cfg-max-pages").value = cfg.agent.max_form_pages;
    document.getElementById("cfg-fields-batch").value = cfg.agent.fields_per_batch;
    document.getElementById("cfg-confidence").value = cfg.agent.confidence_threshold;
    document.getElementById("cfg-snap-chars").value = cfg.agent.max_snapshot_chars;
    document.getElementById("cfg-wait-sec").value = cfg.agent.page_transition_wait_seconds;
    document.getElementById("cfg-max-resume").value = cfg.search.max_resume_chars;

    document.getElementById("cfg-headless").checked = cfg.agent.headless;
    document.getElementById("cfg-fast-alias").checked = cfg.agent.enable_fast_alias_match;
    document.getElementById("cfg-semantic-nav").checked = cfg.agent.enable_semantic_navigation !== false;
    document.getElementById("cfg-auto-google-sso").checked = cfg.agent.auto_google_sso !== false;
    document.getElementById("cfg-smart-fill").checked = Boolean(cfg.agent.smart_fill_from_resume);
    document.getElementById("cfg-prompt-optional").checked = cfg.agent.prompt_for_optional_unmatched;
    document.getElementById("cfg-auto-advance").checked = cfg.agent.auto_advance_pages;
    document.getElementById("cfg-pause-submit").checked = cfg.agent.pause_before_submit;

    document.getElementById("mcp-servers-json").value = JSON.stringify(mcp, null, 2);
  }

  document.getElementById("save-openrouter-key-btn").addEventListener("click", async () => {
    const input = document.getElementById("openrouter-key-input");
    const apiKey = input.value.trim();
    if (!apiKey) return alert("Enter an OpenRouter API key first.");
    try {
      const data = await saveAndActivateOpenRouterKey(apiKey);
      input.value = "";
      await refreshOpenRouterKeyStatus();
      refreshHealth();
      alert("OpenRouter key saved safely and activated.");
    } catch (err) {
      alert(err.message);
    }
  });

  document.getElementById("test-openrouter-key-btn").addEventListener("click", async () => {
    const btn = document.getElementById("test-openrouter-key-btn");
    btn.disabled = true;
    btn.textContent = "Testing...";
    try {
      const res = await fetch("/api/secrets/openrouter/test", { method: "POST" });
      const data = await res.json();
      if (data.connected) {
        alert("OpenRouter connection succeeded!");
      } else {
        alert(`OpenRouter check failed: ${data.error || "Unknown error"}`);
      }
    } finally {
      btn.disabled = false;
      btn.textContent = "Test Key";
    }
  });

  document.getElementById("clear-openrouter-key-btn").addEventListener("click", async () => {
    await fetch("/api/secrets/openrouter", { method: "DELETE" });
    await refreshOpenRouterKeyStatus();
    refreshHealth();
  });

  document.getElementById("save-config-btn").addEventListener("click", async () => {
    const patch = {
      llm: {
        provider: document.getElementById("cfg-llm-provider").value
      },
      openrouter: {
        model: document.getElementById("cfg-or-model").value.trim() || "qwen/qwen3.8-flash",
        max_tokens: Number(document.getElementById("cfg-or-max-tokens").value) || 1500
      },
      ollama: {
        base_url: document.getElementById("cfg-ollama-url").value.trim(),
        model: document.getElementById("cfg-ollama-model").value.trim(),
        num_ctx: Number(document.getElementById("cfg-num-ctx").value),
        temperature: Number(document.getElementById("cfg-temperature").value),
        num_predict: Number(document.getElementById("cfg-num-predict").value),
        keep_alive: document.getElementById("cfg-keep-alive").value.trim()
      },
      search: {
        max_resume_chars: Number(document.getElementById("cfg-max-resume").value)
      },
      agent: {
        max_form_pages: Number(document.getElementById("cfg-max-pages").value),
        fields_per_batch: Number(document.getElementById("cfg-fields-batch").value),
        confidence_threshold: Number(document.getElementById("cfg-confidence").value),
        max_snapshot_chars: Number(document.getElementById("cfg-snap-chars").value),
        page_transition_wait_seconds: Number(document.getElementById("cfg-wait-sec").value),
        headless: document.getElementById("cfg-headless").checked,
        enable_fast_alias_match: document.getElementById("cfg-fast-alias").checked,
        enable_semantic_navigation: document.getElementById("cfg-semantic-nav").checked,
        auto_google_sso: document.getElementById("cfg-auto-google-sso").checked,
        smart_fill_from_resume: document.getElementById("cfg-smart-fill").checked,
        prompt_for_optional_unmatched: document.getElementById("cfg-prompt-optional").checked,
        auto_advance_pages: document.getElementById("cfg-auto-advance").checked,
        pause_before_submit: document.getElementById("cfg-pause-submit").checked
      }
    };
    const res = await fetch("/api/config", {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(patch)
    });
    if (res.ok) {
      refreshHealth();
      alert("Saved config.json!");
    } else {
      alert("Error saving config.");
    }
  });

  document.getElementById("save-mcp-btn").addEventListener("click", async () => {
    try {
      const parsed = JSON.parse(document.getElementById("mcp-servers-json").value);
      const res = await fetch("/api/mcp-servers", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(parsed)
      });
      if (!res.ok) throw new Error("Invalid MCP config");
      alert("Saved mcp_servers.json!");
    } catch (err) {
      alert("Failed: " + err.message);
    }
  });

  // History tab
  async function loadHistory() {
    const res = await fetch("/api/applications");
    const data = await res.json();
    const list = document.getElementById("history-list");
    const apps = data.applications || [];
    if (!apps.length) {
      list.innerHTML = `<div class="muted">No applications recorded yet.</div>`;
      return;
    }
    list.innerHTML = apps.map(a => `
      <div class="job-card">
        <div>
          <div class="job-title">${esc(a.job_title)} — ${esc(a.company)}</div>
          <div class="job-meta">${esc(a.apply_url)}</div>
          <div class="muted">${esc(a.timestamp)} • Filled ${a.filled_count} fields</div>
        </div>
        <span class="chip ${a.outcome === "submitted" ? "green" : "amber"}">${esc(a.outcome)}</span>
      </div>
    `).join("");
  }
  document.getElementById("reload-history-btn").addEventListener("click", loadHistory);

  // Init
  refreshHealth();
  refreshSmartResumeStatus();
  setInterval(refreshHealth, 15000);
})();
