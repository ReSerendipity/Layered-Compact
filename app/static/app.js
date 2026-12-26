/* Layered-Compact workbench UI.  No build step, no external dependencies. */
(() => {
  "use strict";

  const state = {
    upload: null,
    reference: null,
    models: null,
    job: null,
    jobMode: null,
    layers: [],
    canvas: null,
    demo: false,
    selectedLayerId: null,
    previewMode: "composite",
    pollTimer: null,
    toastTimer: null,
    exportId: null,
  };

  const $ = (id) => document.getElementById(id);
  const STATUS_TEXT = {
    QUEUED: "排队中",
    RUNNING: "运行中",
    SUCCEEDED: "已完成",
    FAILED: "失败",
    CANCELLED: "已取消",
    TIMEOUT: "超时",
  };

  function esc(value) {
    return String(value ?? "").replace(/[&<>"']/g, (ch) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    }[ch]));
  }

  function fmtBytes(bytes) {
    if (!bytes && bytes !== 0) return "—";
    if (bytes < 1024) return `${bytes} B`;
    if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
    return `${(bytes / (1024 * 1024)).toFixed(2)} MB`;
  }

  function toast(message, kind = "") {
    const node = $("toast");
    node.textContent = message;
    node.className = `toast ${kind}`;
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => node.classList.add("hidden"), 4200);
  }

  async function api(path, options = {}) {
    const response = await fetch(path, options);
    const text = await response.text();
    let data = null;
    try { data = text ? JSON.parse(text) : null; } catch (_) { data = { raw: text }; }
    if (!response.ok) {
      const err = data && data.error ? data.error : {};
      const error = new Error(err.message || `HTTP ${response.status}`);
      error.code = err.code || `HTTP_${response.status}`;
      error.details = err.details || null;
      throw error;
    }
    return data;
  }

  function errorText(error) {
    let message = error.message || "请求失败";
    const missing = error.details && error.details.missing;
    if (Array.isArray(missing) && missing.length) {
      message += "：" + missing.map((item) => item.hint || item.item).join("；");
    }
    return message;
  }

  function chipClass(status) {
    if (status === "READY" || status === "SUCCEEDED") return "chip-ok";
    if (status === "NOT_READY" || status === "QUEUED" || status === "RUNNING") return "chip-warn";
    if (status === "FAILED" || status === "TIMEOUT") return "chip-danger";
    return "chip-muted";
  }

  // ----------------------------------------------------------------- uploads
  async function uploadFile(file, role) {
    if (!file) return;
    const form = new FormData();
    form.append("file", file);
    form.append("role", role);
    toast(role === "source" ? "上传原图…" : "上传参考图…");
    try {
      const data = await api("/api/uploads", { method: "POST", body: form });
      if (role === "source") {
        state.upload = data;
        const preview = $("sourcePreview");
        preview.src = `${data.url}?t=${Date.now()}`;
        preview.classList.remove("hidden");
        $("sourceMeta").textContent = `${data.width} × ${data.height} · ${data.format} · ${fmtBytes(data.bytes)} · ${data.sha256.slice(0, 12)}…`;
      } else {
        state.reference = data;
        const preview = $("referencePreview");
        preview.src = `${data.url}?t=${Date.now()}`;
        preview.classList.remove("hidden");
        $("referenceMeta").textContent = `${data.width} × ${data.height} · ${data.format} · ${fmtBytes(data.bytes)}`;
      }
      toast(`已上传${role === "source" ? "原图" : "参考图"}`, "ok");
      return data;
    } catch (error) {
      toast(errorText(error), "error");
      return null;
    }
  }

  function setupDrop(dropEl, inputEl, role) {
    ["dragenter", "dragover"].forEach((name) => {
      dropEl.addEventListener(name, (event) => {
        event.preventDefault();
        dropEl.classList.add("dragover");
      });
    });
    ["dragleave", "drop"].forEach((name) => {
      dropEl.addEventListener(name, (event) => {
        event.preventDefault();
        dropEl.classList.remove("dragover");
      });
    });
    dropEl.addEventListener("drop", (event) => {
      const file = event.dataTransfer && event.dataTransfer.files && event.dataTransfer.files[0];
      if (file) uploadFile(file, role);
    });
    inputEl.addEventListener("change", () => {
      const file = inputEl.files && inputEl.files[0];
      if (file) uploadFile(file, role);
      inputEl.value = "";
    });
  }

  // ------------------------------------------------------------------ batch queue
  $("batchSelect").addEventListener("click", () => $("batchInput").click());
  $("batchInput").addEventListener("change", async () => {
    const files = Array.from($("batchInput").files || []).slice(0, 8);
    $("batchInput").value = "";
    if (!files.length) return;
    const panel = $("batchPanel");
    panel.hidden = false;
    panel.textContent = `正在上传 ${files.length} 张…`;
    const ids = [];
    for (const file of files) {
      const data = await uploadFile(file, "source");
      if (data) ids.push(data.upload_id);
    }
    if (!ids.length) { panel.textContent = "没有成功上传的图片。"; return; }
    try {
      const created = await api("/api/jobs/batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ upload_ids: ids, mode: "demo", params: {} }),
      });
      state.batchJobs = created.jobs.map((job) => job.job_id);
      panel.innerHTML = created.jobs.map((job) => `<div class="meta-line" data-job="${esc(job.job_id)}">${esc(job.job_id)} · 排队中</div>`).join("");
      for (;;) {
        await new Promise((resolve) => setTimeout(resolve, 600));
        const states = await Promise.all(state.batchJobs.map(async (id) => {
          const response = await fetch(`/api/jobs/${encodeURIComponent(id)}`);
          return response.ok ? await response.json() : { status: "GONE", progress: 0 };
        }));
        states.forEach((job) => {
          const row = panel.querySelector(`[data-job="${job.job_id}"]`);
          if (row) row.textContent = `${job.job_id} · ${job.status} · ${job.progress ?? 0}%`;
        });
        if (states.every((job) => ["SUCCEEDED", "FAILED", "CANCELLED"].includes(job.status))) {
          toast("批量队列已完成", "ok");
          break;
        }
      }
    } catch (error) { panel.textContent = `批量队列失败：${error.message}`; }
  });
  async function refreshModels() {
    try {
      const data = await api("/api/models");
      state.models = data;
      renderModels(data);
    } catch (error) {
      toast(errorText(error), "error");
    }
  }

  function renderModels(data) {
    const container = $("modelList");
    const models = data.models || [];
    container.innerHTML = models.map((model) => {
      const chips = `<span class="chip ${chipClass(model.state)}">${esc(model.state)}</span>`;
      const weights = (model.weights || []).map((weight) => {
        const size = weight.size_gb === null || weight.size_gb === undefined ? "—" : `${weight.size_gb}GB`;
        return `
        <div class="weight-line">
          <span title="${esc(weight.url)}">${esc(weight.key)} · ${esc(size)}${weight.optional ? " · 可选" : ""}</span>
          <span class="${weight.present ? "ok" : "missing"}">${weight.present ? "已就位" : "缺失"}</span>
        </div>`;
      }).join("");
      const optional = (model.optional_capabilities || []).map((cap) => `
        <div class="weight-line" title="${esc(cap.reason)}">
          <span>可选：${esc(cap.label)}</span>
          <span class="${cap.available ? "ok" : "missing"}">${cap.available ? "就绪（未真实回归）" : "缺失"}</span>
        </div>`).join("");
      const loadable = model.role !== "comparison_only" && model.state !== "READY";
      return `
        <div class="model-card">
          <div class="model-head">
            <div>
              <div class="model-name">${esc(model.display_name)}</div>
              <div class="model-role">${esc(model.role)} · ${esc(model.code_license || "")}</div>
            </div>
            ${chips}
          </div>
          <p class="model-reason">${esc(model.state_reason || "")}</p>
          <div class="model-weights">${weights}${optional}</div>
          <div class="model-actions">
            ${loadable ? `<button class="btn btn-small btn-secondary" data-load="${esc(model.id)}" type="button">预检并加载</button>` : ""}
            ${model.code_url ? `<a class="hint" href="${esc(model.code_url)}" target="_blank" rel="noopener">官方代码 ↗</a>` : ""}
          </div>
        </div>`;
    }).join("");
    const seethrough = models.find((model) => model.id === "seethrough");
    const ready = seethrough && seethrough.state === "READY";
    $("runRealBtn").disabled = !ready;
    if (ready) {
      $("realHint").textContent = "预检通过：首次真实任务会在子进程中加载官方模型。";
      $("realHint").className = "hint";
    } else {
      const missing = seethrough && seethrough.missing && seethrough.missing.length
        ? seethrough.missing.map((item) => item.hint || item.item).join("；")
        : "官方仓库或权重缺失";
      $("realHint").textContent = `真实拆层不可用：${missing}`;
      $("realHint").className = "hint warn";
    }
  }

  async function loadModel(modelId) {
    toast(`预检 ${modelId}…`);
    try {
      const result = await api(`/api/models/${encodeURIComponent(modelId)}/load`, { method: "POST" });
      toast(result.message || "预检通过", "ok");
      await refreshModels();
    } catch (error) {
      toast(errorText(error), "error");
      await refreshModels();
    }
  }

  // -------------------------------------------------------------------- jobs
  function collectParams() {
    return {
      resolution: Number($("resolution").value),
      steps: Number($("steps").value),
      seed: Number($("seed").value),
      low_vram_mode: $("lowVramMode").value,
      depth_resolution: Number($("depthResolution").value),
      tag_preset: $("tagPreset").value,
      tblr_split: $("tblrSplit").checked,
      timeout_s: 900,
    };
  }

  async function startJob(mode) {
    if (!state.upload) {
      toast("请先导入原图", "error");
      return;
    }
    const body = {
      upload_id: state.upload.upload_id,
      mode,
      params: collectParams(),
    };
    if (state.reference) body.reference_upload_id = state.reference.upload_id;
    try {
      const job = await api("/api/jobs", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      state.job = job;
      state.jobMode = mode;
      state.layers = [];
      state.demo = mode === "demo";
      renderJob(job);
      setDemoBanner(mode === "demo", "DEMO 任务：结果是程序化合成示例，不代表真实拆层。");
      $("layerList").innerHTML = `<p class="muted">任务运行中…</p>`;
      $("layerCount").textContent = "0 层";
      setExportEnabled(false);
      trackJob(job.job_id);
      toast(mode === "demo" ? "DEMO 任务已提交" : "真实拆层任务已提交");
    } catch (error) {
      toast(errorText(error), "error");
    }
  }

  function renderJob(job) {
    $("jobPanel").classList.remove("hidden");
    const progress = Math.max(0, Math.min(100, Number(job.progress || 0)));
    $("jobStatus").textContent = STATUS_TEXT[job.status] || job.status;
    $("jobProgressText").textContent = `${progress}%`;
    $("jobProgressBar").style.width = `${progress}%`;
    $("jobStage").textContent = `${job.stage || ""}${job.message ? " · " + job.message : ""}`;
    $("cancelBtn").classList.toggle("hidden", ["SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT"].includes(job.status));
  }

  function trackJob(jobId) {
    clearTimeout(state.pollTimer);
    const poll = async () => {
      try {
        const job = await api(`/api/jobs/${encodeURIComponent(jobId)}`);
        state.job = job;
        renderJob(job);
        if (job.demo) {
          setDemoBanner(true, job.note || "DEMO 合成示例，不代表真实拆层。");
        }
        if (["SUCCEEDED", "FAILED", "CANCELLED", "TIMEOUT"].includes(job.status)) {
          state.pollTimer = null;
          if (job.status === "SUCCEEDED") {
            await loadLayers(job);
            toast("任务完成", "ok");
          } else if (job.status === "FAILED") {
            const error = job.error || {};
            toast(`${error.code || "FAILED"}：${error.message || "任务失败"}`, "error");
          } else {
            toast(`任务${STATUS_TEXT[job.status] || job.status}`, "error");
          }
          return;
        }
        state.pollTimer = setTimeout(poll, 650);
      } catch (error) {
        state.pollTimer = null;
        toast(errorText(error), "error");
      }
    };
    state.pollTimer = setTimeout(poll, 300);
  }

  async function cancelJob() {
    if (!state.job) return;
    try {
      const job = await api(`/api/jobs/${encodeURIComponent(state.job.job_id)}/cancel`, { method: "POST" });
      state.job = job;
      renderJob(job);
      toast("已发送取消请求");
    } catch (error) {
      toast(errorText(error), "error");
    }
  }

  // ------------------------------------------------------------------ layers
  async function loadLayers(job = state.job) {
    if (!job) return;
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(job.job_id)}/layers`);
      state.layers = data.layers || [];
      state.canvas = data.canvas;
      state.demo = Boolean(data.demo);
      state.selectedLayerId = state.layers.length ? state.layers[state.layers.length - 1].id : null;
      setDemoBanner(state.demo, data.demo_notice || "DEMO 合成示例，不代表真实拆层。");
      renderLayers();
      setExportEnabled(state.layers.length > 0);
      $("sortDepthBtn").disabled = !state.layers.some((layer) => layer.depth !== null && layer.depth !== undefined);
      if (state.layers.length) {
        setPreviewMode("composite");
      }
    } catch (error) {
      toast(errorText(error), "error");
    }
  }

  function renderLayers() {
    const container = $("layerList");
    $("layerCount").textContent = `${state.layers.length} 层`;
    if (!state.layers.length) {
      container.innerHTML = `<p class="muted">尚无图层。</p>`;
      return;
    }
    container.innerHTML = state.layers.map((layer, index) => `
      <div class="layer-row ${layer.id === state.selectedLayerId ? "selected" : ""}" data-layer="${esc(layer.id)}">
        <img class="layer-thumb" src="${esc(layer.url)}" alt="${esc(layer.name)}" loading="lazy" />
        <div class="layer-main">
          <input class="layer-name-input" data-name="${esc(layer.id)}" value="${esc(layer.name)}" maxlength="64" aria-label="图层名" />
          <div class="layer-meta">${esc(layer.width)}×${esc(layer.height)} @ (${esc(layer.left)},${esc(layer.top)}) · 序 ${index} · depth ${layer.depth === null || layer.depth === undefined ? "—" : Number(layer.depth).toFixed(3)}</div>
        </div>
        <div class="layer-tools">
          <input class="layer-check" type="checkbox" data-visible="${esc(layer.id)}" ${layer.visible ? "checked" : ""} title="显示/隐藏" />
          <button class="icon-btn" data-up="${esc(layer.id)}" type="button" title="上移">↑</button>
          <button class="icon-btn" data-down="${esc(layer.id)}" type="button" title="下移">↓</button>
          <button class="icon-btn" data-download="${esc(layer.id)}" type="button" title="导出单层">⇩</button>
        </div>
      </div>`).join("");

    container.querySelectorAll(".layer-row").forEach((row) => {
      row.addEventListener("click", (event) => {
        if (event.target.closest("button, input, a")) return;
        selectLayer(row.dataset.layer);
      });
    });
    container.querySelectorAll("[data-name]").forEach((input) => {
      input.addEventListener("change", () => renameLayer(input.dataset.name, input.value));
    });
    container.querySelectorAll("[data-visible]").forEach((input) => {
      input.addEventListener("change", () => toggleVisible(input.dataset.visible, input.checked));
    });
    container.querySelectorAll("[data-up]").forEach((button) => {
      button.addEventListener("click", () => moveLayer(button.dataset.up, -1));
    });
    container.querySelectorAll("[data-down]").forEach((button) => {
      button.addEventListener("click", () => moveLayer(button.dataset.down, 1));
    });
    container.querySelectorAll("[data-download]").forEach((button) => {
      button.addEventListener("click", () => downloadLayer(button.dataset.download));
    });
  }

  function findLayer(layerId) {
    return state.layers.find((layer) => layer.id === layerId) || null;
  }

  function selectLayer(layerId) {
    const layer = findLayer(layerId);
    if (!layer) return;
    state.selectedLayerId = layerId;
    state.previewMode = "layer";
    document.querySelectorAll(".tab").forEach((tab) => tab.classList.toggle("active", tab.dataset.mode === "layer"));
    showPreview(layer.url, `单层：${layer.name} · ${layer.width}×${layer.height} @ (${layer.left},${layer.top})`);
    renderLayers();
  }

  async function renameLayer(layerId, rawName) {
    const layer = findLayer(layerId);
    if (!layer) return;
    const name = String(rawName || "").trim();
    if (!name || name === layer.name) return;
    try {
      const result = await api(`/api/jobs/${encodeURIComponent(state.job.job_id)}/layers/${encodeURIComponent(layerId)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name }),
      });
      layer.name = result.layer.name;
      toast("图层已重命名", "ok");
      renderLayers();
    } catch (error) {
      toast(errorText(error), "error");
      renderLayers();
    }
  }

  async function toggleVisible(layerId, visible) {
    try {
      const result = await api(`/api/jobs/${encodeURIComponent(state.job.job_id)}/layers/${encodeURIComponent(layerId)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ visible }),
      });
      const layer = findLayer(layerId);
      if (layer) layer.visible = result.layer.visible;
      toast(visible ? "图层已显示" : "图层已隐藏", "ok");
    } catch (error) {
      toast(errorText(error), "error");
      renderLayers();
    }
  }

  async function moveLayer(layerId, delta) {
    const index = state.layers.findIndex((layer) => layer.id === layerId);
    const target = index + delta;
    if (index < 0 || target < 0 || target >= state.layers.length) return;
    const ids = state.layers.map((layer) => layer.id);
    [ids[index], ids[target]] = [ids[target], ids[index]];
    try {
      const data = await api(`/api/jobs/${encodeURIComponent(state.job.job_id)}/layers/order`, {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids }),
      });
      state.layers = data.layers;
      renderLayers();
      toast("图层顺序已更新", "ok");
    } catch (error) {
      toast(errorText(error), "error");
    }
  }

  function downloadLayer(layerId) {
    const layer = findLayer(layerId);
    if (!layer) return;
    window.open(layer.url, "_blank", "noopener");
  }

  // ----------------------------------------------------------------- preview
  function showPreview(url, caption) {
    const image = $("previewImage");
    image.src = `${url}${url.includes("?") ? "&" : "?"}t=${Date.now()}`;
    image.classList.remove("hidden");
    $("previewEmpty").classList.add("hidden");
    $("previewCaption").textContent = caption;
  }

  function setPreviewMode(mode) {
    state.previewMode = mode;
    document.querySelectorAll(".tab").forEach((tab) => tab.classList.toggle("active", tab.dataset.mode === mode));
    if (!state.job || !state.layers.length) {
      toast("尚无图层可预览", "error");
      return;
    }
    const base = `/api/jobs/${encodeURIComponent(state.job.job_id)}`;
    if (mode === "composite") {
      showPreview(`${base}/composite.png`, `合成预览 · ${state.canvas.width}×${state.canvas.height} · 隐藏图层不参与`);
    } else if (mode === "layer") {
      const layer = findLayer(state.selectedLayerId) || state.layers[0];
      selectLayer(layer.id);
    } else if (mode === "depth") {
      showPreview(`${base}/depth.png`, "深度预览 · 亮=近，暗=远（DEMO 为合成深度）");
    }
  }

  // ----------------------------------------------------------------- exports
  function setExportEnabled(enabled) {
    $("exportPng").disabled = !enabled;
    $("exportPsd").disabled = !enabled;
    $("exportLayersZip").disabled = !enabled;
    $("exportCompositeZip").disabled = !enabled;
    if (!enabled) {
      $("sortDepthBtn").disabled = true;
    }
  }

  async function exportPngZip(scope) {
    if (!state.job) return;
    try {
      const response = await fetch(`/api/jobs/${encodeURIComponent(state.job.job_id)}/export/pngs`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ scope }),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `layered_${state.job.job_id}_${scope}.zip`;
      document.body.appendChild(link); link.click(); link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 10_000);
      toast(`${scope === "layers" ? "单层" : "合成"} PNG ZIP 已下载`, "ok");
    } catch (error) { toast(`ZIP 导出失败：${error.message}`, "error"); }
  }

  $("exportLayersZip").addEventListener("click", () => exportPngZip("layers"));
  $("exportCompositeZip").addEventListener("click", () => exportPngZip("composite"));

  async function exportArtifact(format) {
    if (!state.job) return;
    if (format === "psd") return exportPsdInBackground();
    toast("正在导出 PNG…");
    try {
      const result = await api(`/api/jobs/${encodeURIComponent(state.job.job_id)}/export`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ format }),
      });
      renderArtifact(result.artifact);
      toast("PNG 导出完成", "ok");
    } catch (error) {
      toast(errorText(error), "error");
    }
  }

  async function exportPsdInBackground() {
    try {
      const created = await api(`/api/jobs/${encodeURIComponent(state.job.job_id)}/exports`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ format: "psd" }),
      });
      state.exportId = created.export_id;
      $("exportCancel").hidden = false;
      $("exportPsd").disabled = true;
      toast("PSD 导出已在后台开始，可继续编辑图层…");
      for (;;) {
        await new Promise((resolve) => setTimeout(resolve, 350));
        const task = await api(`/api/exports/${encodeURIComponent(created.export_id)}`);
        $("jobProgressText").textContent = `PSD ${task.progress}%`;
        $("jobProgressBar").style.width = `${task.progress}%`;
        if (task.status === "done") {
          renderArtifact(task.artifact);
          toast("PSD 导出并通过 reopen 验证", "ok");
          break;
        }
        if (task.status === "error") {
          toast(task.error?.message || "PSD 导出失败", "error");
          if (task.error?.details?.verification) renderVerification(task.error.details.verification);
          break;
        }
        if (task.status === "canceled") { toast("PSD 导出已取消"); break; }
      }
    } catch (error) {
      toast(errorText(error), "error");
    } finally {
      state.exportId = null;
      $("exportCancel").hidden = true;
      setExportEnabled(state.layers.length > 0);
    }
  }

  $("exportCancel").addEventListener("click", async () => {
    if (!state.exportId) return;
    try {
      await api(`/api/exports/${encodeURIComponent(state.exportId)}/cancel`, { method: "POST" });
      toast("已请求取消 PSD 导出");
    } catch (error) { toast(errorText(error), "error"); }
  });

  function renderArtifact(artifact) {
    const container = $("exportResult");
    const links = `
      <div class="artifact-line">
        <a href="${esc(artifact.url)}" download="${esc(artifact.filename)}">下载 ${esc(artifact.filename)}</a>
        <span class="muted">${esc(artifact.format.toUpperCase())} · ${fmtBytes(artifact.bytes)}</span>
      </div>`;
    container.innerHTML = links;
    if (artifact.verification) renderVerification(artifact.verification);
  }

  function renderVerification(verification) {
    const container = $("exportResult");
    const rows = (verification.checks || []).map((check) => `
      <tr>
        <td>${esc(check.name)}</td>
        <td class="${check.ok ? "ok" : "bad"}">${check.ok ? "PASS" : "FAIL"}</td>
        <td>${esc(JSON.stringify(check.expected ?? ""))}</td>
        <td>${esc(JSON.stringify(check.actual ?? ""))}</td>
      </tr>`).join("");
    const summary = `<div class="verify-summary">PSD reopen：<span class="${verification.ok ? "ok" : "bad"}">${verification.ok ? "通过" : "失败"}</span> · 图层 ${esc(verification.layer_count)} · 画布 ${esc(JSON.stringify(verification.psd_size))}</div>`;
    container.innerHTML = (container.innerHTML || "") + summary + `
      <table class="verify-table">
        <thead><tr><th>检查</th><th>结果</th><th>期望</th><th>实际</th></tr></thead>
        <tbody>${rows}</tbody>
      </table>`;
  }

  // ------------------------------------------------------------------- system
  function setDemoBanner(show, message) {
    const banner = $("demoBanner");
    banner.classList.toggle("hidden", !show);
    if (show && message) {
      banner.innerHTML = `<strong>DEMO</strong> ${esc(message)}`;
    }
  }

  async function refreshHealth() {
    try {
      const data = await api("/api/health");
      $("modeChip").textContent = data.mode;
      $("modeChip").className = "chip chip-warn";
      document.title = `${data.app} · ${data.mode}`;
    } catch (error) {
      $("modeChip").textContent = "后端不可用";
      $("modeChip").className = "chip chip-danger";
      toast(errorText(error), "error");
    }
  }

  async function unloadModels() {
    try {
      const result = await api("/api/system/unload", { method: "POST" });
      toast(`已释放：${JSON.stringify(result.states)}`, "ok");
      await refreshModels();
    } catch (error) {
      toast(errorText(error), "error");
    }
  }

  // ------------------------------------------------------- 桌面壳完整资产集更新
  function desktopBridge() {
    const tauri = window.__TAURI__;
    if (!tauri || !tauri.core || typeof tauri.core.invoke !== "function") return null;
    return tauri;
  }

  function formatUpdateBytes(bytes) {
    const value = Number(bytes) || 0;
    if (value >= 1024 * 1024 * 1024) return `${(value / (1024 * 1024 * 1024)).toFixed(2)} GB`;
    if (value >= 1024 * 1024) return `${(value / (1024 * 1024)).toFixed(1)} MB`;
    return `${(value / 1024).toFixed(1)} KB`;
  }

  async function checkDesktopUpdate() {
    const tauri = desktopBridge();
    if (!tauri) {
      toast("浏览器模式无桌面桥，更新请在桌面应用内操作", "");
      return;
    }
    const button = $("updateBtn");
    button.disabled = true;
    try {
      const info = await tauri.core.invoke("check_update");
      if (!info) {
        toast("当前已是最新版本", "ok");
        return;
      }
      const ok = window.confirm(
        `发现新版本 v${info.version}\n` +
          `完整资产集：安装包 + ${info.volume_count} 个数据卷，共 ${formatUpdateBytes(info.total_bytes)}。\n` +
          "下载并全部通过 SHA256 校验后，应用会关闭，安装器完成安装并自动重启。是否继续？"
      );
      if (!ok) {
        toast(`已暂缓更新 v${info.version}`, "");
        return;
      }
      toast(`开始下载 v${info.version} 完整资产集…`, "");
      await tauri.core.invoke("install_update", { info });
    } catch (error) {
      toast(`更新失败：${error && error.message ? error.message : error}`, "error");
    } finally {
      button.disabled = false;
    }
  }

  function bindDesktopUpdate() {
    const tauri = desktopBridge();
    if (!tauri) return;
    const button = $("updateBtn");
    button.classList.remove("hidden");
    button.addEventListener("click", checkDesktopUpdate);
    if (tauri.event && typeof tauri.event.listen === "function") {
      tauri.event.listen("update-progress", (event) => {
        const payload = event.payload || {};
        const percent = Math.round((Number(payload.ratio) || 0) * 100);
        toast(
          `更新：${payload.file || "资产"}（${payload.index || 0}/${payload.total || 0}，${percent}%）`,
          ""
        );
      });
    }
  }

  // --------------------------------------------------------------------- init
  function bind() {
    setupDrop($("sourceDrop"), $("sourceInput"), "source");
    setupDrop($("referenceDrop"), $("referenceInput"), "reference");
    $("runDemoBtn").addEventListener("click", () => startJob("demo"));
    $("runRealBtn").addEventListener("click", () => startJob("seethrough"));
    $("cancelBtn").addEventListener("click", cancelJob);
    $("exportPng").addEventListener("click", () => exportArtifact("png"));
    $("exportPsd").addEventListener("click", () => exportArtifact("psd"));
    $("sortDepthBtn").addEventListener("click", async () => {
      if (!state.job) return;
      try {
        const data = await api(`/api/jobs/${encodeURIComponent(state.job.job_id)}/sort-by-depth`, { method: "POST" });
        state.layers = data.layers;
        renderLayers();
        toast("已按深度从远到近重排", "ok");
      } catch (error) {
        toast(errorText(error), "error");
      }
    });
    $("refreshBtn").addEventListener("click", async () => {
      await Promise.all([refreshHealth(), refreshModels()]);
      toast("状态已刷新", "ok");
    });
    $("unloadBtn").addEventListener("click", unloadModels);
    $("modelList").addEventListener("click", (event) => {
      const button = event.target.closest("[data-load]");
      if (button) loadModel(button.dataset.load);
    });
    document.querySelectorAll(".tab").forEach((tab) => {
      tab.addEventListener("click", () => setPreviewMode(tab.dataset.mode));
    });
  }

  async function init() {
    bind();
    bindDesktopUpdate();
    setExportEnabled(false);
    await Promise.all([refreshHealth(), refreshModels()]);
  }

  document.addEventListener("DOMContentLoaded", init);
})();
