const state = {
  catalogs: [],
  activeCatalogId: null,
  items: [],
  observabilityRuns: [],
  activeScreen: "workflow-screen",
};

const uploadForm = document.getElementById("upload-form");
const fileInput = document.getElementById("pdf-file");
const uploadDropzone = document.getElementById("upload-dropzone");
const uploadFileName = document.getElementById("upload-file-name");
const processCatalogBtn = document.getElementById("process-catalog-btn");
const uploadFeedback = document.getElementById("upload-feedback");
const catalogList = document.getElementById("catalog-list");
const itemsEmpty = document.getElementById("items-empty");
const itemsTable = document.getElementById("items-table");
const itemsTbody = document.getElementById("items-tbody");
const generatedList = document.getElementById("generated-list");
const observabilityEmpty = document.getElementById("observability-empty");
const observabilityPanel = document.getElementById("observability-panel");
const observabilityRunsList = document.getElementById("observability-runs");
const obsMethod = document.getElementById("obs-method");
const obsTemplateMatch = document.getElementById("obs-template-match");
const obsQuality = document.getElementById("obs-quality");
const obsAiUsed = document.getElementById("obs-ai-used");
const observabilityCatalogSelect = document.getElementById("observability-catalog-select");

const marginModal = document.getElementById("margin-modal");
const marginInput = document.getElementById("margin-input");
const onlySelectedInput = document.getElementById("only-selected-input");
const generationOverlay = document.getElementById("generation-overlay");
const generationStatusText = document.getElementById("generation-status-text");
const generationProgressBar = document.getElementById("generation-progress-bar");
const generationProgressValue = document.getElementById("generation-progress-value");
const generateBtn = document.getElementById("generate-btn");
const step2Panel = document.getElementById("step-2-panel");
const step2Actions = document.querySelectorAll(".step2-action");

const formatMoney = (value) =>
  Number(value || 0).toLocaleString("pt-BR", {
    style: "currency",
    currency: "BRL",
  });

async function requestJson(url, options = {}) {
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(data.detail || "Erro na requisição.");
  }
  return data;
}

function showItemsTable(show) {
  itemsEmpty.classList.toggle("hidden", show);
  itemsTable.classList.toggle("hidden", !show);
}

function updateUploadButtonState() {
  processCatalogBtn.disabled = !Boolean(fileInput.files && fileInput.files.length);
}

function updateStep2State() {
  const canUseStep2 = Boolean(state.activeCatalogId) && state.items.length > 0;
  step2Panel.classList.toggle("disabled", !canUseStep2);
  step2Actions.forEach((button) => {
    button.disabled = !canUseStep2;
  });
  if (!canUseStep2) {
    showItemsTable(false);
    itemsEmpty.textContent = "Carregue um catálogo no Passo 1 para visualizar os itens.";
  }
}

function setGenerationUi(isBusy, progress = 0, message = "") {
  generationOverlay.classList.toggle("hidden", !isBusy);
  document.body.classList.toggle("is-busy", isBusy);
  generateBtn.disabled = isBusy;
  generateBtn.classList.toggle("opacity-50", isBusy);
  generateBtn.classList.toggle("cursor-not-allowed", isBusy);

  const boundedProgress = Math.max(0, Math.min(100, Number(progress) || 0));
  generationProgressBar.style.width = `${boundedProgress}%`;
  generationProgressValue.textContent = `${boundedProgress}%`;
  generationStatusText.textContent = message || "Processando...";
}

async function monitorGenerationJob(jobId) {
  let keepPolling = true;
  while (keepPolling) {
    const job = await requestJson(`/api/generation-jobs/${jobId}`);
    setGenerationUi(true, job.progress, job.message);

    if (job.status === "completed") {
      setGenerationUi(true, 100, "Catálogo gerado com sucesso.");
      await fetchGenerated();
      setTimeout(() => {
        setGenerationUi(false, 0, "Iniciando processamento...");
        if (job.download_url) {
          window.open(job.download_url, "_blank");
        }
      }, 400);
      keepPolling = false;
      return;
    }

    if (job.status === "failed") {
      setGenerationUi(false, 0, "Iniciando processamento...");
      alert(job.message || "Falha ao gerar catálogo.");
      keepPolling = false;
      return;
    }

    await new Promise((resolve) => setTimeout(resolve, 900));
  }
}

function setActiveScreen(screenId) {
  state.activeScreen = screenId;
  document.querySelectorAll(".screen").forEach((screen) => {
    screen.classList.toggle("hidden", screen.id !== screenId);
  });
  document.querySelectorAll(".menu-btn").forEach((btn) => {
    btn.classList.toggle("active", btn.dataset.screen === screenId);
  });
}

function renderCatalogSelectors() {
  const options = state.catalogs
    .map((catalog) => {
      const selected = state.activeCatalogId === catalog.id ? "selected" : "";
      return `<option value="${catalog.id}" ${selected}>${catalog.file_name}</option>`;
    })
    .join("");

  observabilityCatalogSelect.innerHTML =
    `<option value="">Selecione um catálogo</option>${options}`;
}

function renderCatalogs() {
  catalogList.innerHTML = "";
  if (!state.catalogs.length) {
    catalogList.innerHTML = `<li class="text-sm text-slate-500">Nenhum catálogo enviado ainda.</li>`;
    return;
  }

  for (const catalog of state.catalogs) {
    const li = document.createElement("li");
    li.className = "rounded-lg border border-slate-200 p-3";
    const isActive = state.activeCatalogId === catalog.id;
    if (isActive) {
      li.classList.add("ring-2", "ring-indigo-300");
    }
    li.innerHTML = `
      <button class="w-full text-left" data-catalog-id="${catalog.id}">
        <p class="font-medium">${catalog.file_name}</p>
        <p class="text-xs text-slate-500">Itens: ${catalog.items_count} | ${new Date(catalog.created_at).toLocaleString("pt-BR")}</p>
        <p class="mt-1 text-xs text-slate-500">
          Método: ${catalog.observability?.extraction_method || "unknown"} |
          Match: ${catalog.observability?.template_match_type || "unknown"} |
          Qualidade: ${Math.round((catalog.observability?.quality_score || 0) * 100)}%
        </p>
      </button>
    `;
    catalogList.appendChild(li);
  }

  catalogList.querySelectorAll("button[data-catalog-id]").forEach((button) => {
    button.addEventListener("click", async () => {
      state.activeCatalogId = Number(button.dataset.catalogId);
      renderCatalogSelectors();
      renderCatalogs();
      await Promise.all([fetchItems(state.activeCatalogId), fetchObservability(state.activeCatalogId)]);
      setActiveScreen("workflow-screen");
    });
  });
}

function renderItems() {
  itemsTbody.innerHTML = "";
  if (!state.items.length) {
    showItemsTable(false);
    itemsEmpty.textContent = "Este catálogo não possui itens extraídos.";
    return;
  }
  showItemsTable(true);

  for (const item of state.items) {
    const tr = document.createElement("tr");
    tr.className = "border-b align-top";
    tr.innerHTML = `
      <td class="p-2">
        <input type="checkbox" data-field="selected" data-id="${item.id}" ${item.selected ? "checked" : ""} />
      </td>
      <td class="p-2">${item.sku_ref || "-"}</td>
      <td class="p-2">
        <input type="text" data-field="name" data-id="${item.id}" value="${(item.name || "").replaceAll('"', "&quot;")}" class="rounded border border-slate-300 px-2 py-1"/>
      </td>
      <td class="p-2">${formatMoney(item.factory_price)}</td>
      <td class="p-2">
        <input type="number" step="0.01" data-field="new_price" data-id="${item.id}" value="${item.new_price ?? ""}" class="rounded border border-slate-300 px-2 py-1"/>
      </td>
      <td class="p-2">
        <textarea data-field="description" data-id="${item.id}" class="rounded border border-slate-300 px-2 py-1">${item.description || ""}</textarea>
      </td>
    `;
    itemsTbody.appendChild(tr);
  }

  itemsTbody.querySelectorAll("input, textarea").forEach((input) => {
    input.addEventListener("change", async (event) => {
      const target = event.target;
      const itemId = Number(target.dataset.id);
      const field = target.dataset.field;
      let value;

      if (field === "selected") {
        value = target.checked;
      } else if (field === "new_price") {
        value = target.value === "" ? null : Number(target.value);
      } else {
        value = target.value;
      }

      try {
        await requestJson(`/api/items/${itemId}`, {
          method: "PATCH",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ [field]: value }),
        });
      } catch (error) {
        alert(error.message);
      }
    });
  });
  updateStep2State();
}

function renderGenerated(generatedCatalogs) {
  generatedList.innerHTML = "";
  if (!generatedCatalogs.length) {
    generatedList.innerHTML = `<li class="text-sm text-slate-500">Nenhum catálogo gerado ainda.</li>`;
    return;
  }
  for (const generated of generatedCatalogs) {
    const li = document.createElement("li");
    li.className = "flex flex-wrap items-center justify-between gap-2 rounded-lg border border-slate-200 p-3";
    li.innerHTML = `
      <div>
        <p class="font-medium">#${generated.id} - ${generated.source_file_name}</p>
        <p class="text-xs text-slate-500">${new Date(generated.created_at).toLocaleString("pt-BR")}</p>
      </div>
      <a href="${generated.download_url}" class="rounded-lg bg-indigo-600 px-3 py-2 text-sm text-white hover:bg-indigo-700">Download PDF</a>
    `;
    generatedList.appendChild(li);
  }
}

function renderObservability() {
  if (!state.activeCatalogId || !state.observabilityRuns.length) {
    observabilityEmpty.classList.remove("hidden");
    observabilityPanel.classList.add("hidden");
    observabilityRunsList.innerHTML = "";
    return;
  }

  const latest = state.observabilityRuns[0];
  observabilityEmpty.classList.add("hidden");
  observabilityPanel.classList.remove("hidden");
  obsMethod.textContent = latest.extraction_method || "-";
  obsTemplateMatch.textContent = latest.template_match_type || "-";
  obsQuality.textContent = `${Math.round((latest.quality_score || 0) * 100)}%`;
  obsAiUsed.textContent = latest.ai_used ? "Sim" : "Não";

  observabilityRunsList.innerHTML = "";
  for (const run of state.observabilityRuns) {
    const li = document.createElement("li");
    li.className = "rounded-lg border border-slate-200 p-3";
    li.innerHTML = `
      <p class="font-medium">${run.extraction_method} (${run.template_match_type})</p>
      <p class="text-xs text-slate-500">
        Qualidade: ${Math.round((run.quality_score || 0) * 100)}% |
        IA: ${run.ai_used ? "Sim" : "Não"} |
        ${new Date(run.created_at).toLocaleString("pt-BR")}
      </p>
    `;
    observabilityRunsList.appendChild(li);
  }
}

async function fetchCatalogs() {
  state.catalogs = await requestJson("/api/catalogs");
  renderCatalogSelectors();
  renderCatalogs();
}

async function fetchItems(catalogId) {
  if (!catalogId) {
    state.items = [];
    updateStep2State();
    renderItems();
    return;
  }
  state.items = await requestJson(`/api/catalogs/${catalogId}/items`);
  renderItems();
}

async function fetchGenerated() {
  const generated = await requestJson("/api/generated");
  renderGenerated(generated);
}

async function fetchObservability(catalogId) {
  if (!catalogId) {
    state.observabilityRuns = [];
    renderObservability();
    return;
  }
  const payload = await requestJson(`/api/catalogs/${catalogId}/observability`);
  state.observabilityRuns = payload.runs || [];
  renderObservability();
}

fileInput.addEventListener("change", () => {
  uploadFileName.textContent = fileInput.files[0]?.name || "";
  updateUploadButtonState();
});

["dragenter", "dragover"].forEach((eventName) => {
  uploadDropzone.addEventListener(eventName, (event) => {
    event.preventDefault();
    uploadDropzone.classList.add("drag-over");
  });
});

["dragleave", "drop"].forEach((eventName) => {
  uploadDropzone.addEventListener(eventName, (event) => {
    event.preventDefault();
    uploadDropzone.classList.remove("drag-over");
  });
});

uploadDropzone.addEventListener("drop", (event) => {
  const dt = event.dataTransfer;
  if (!dt || !dt.files || !dt.files.length) {
    return;
  }
  fileInput.files = dt.files;
  uploadFileName.textContent = dt.files[0]?.name || "";
  updateUploadButtonState();
});

uploadDropzone.addEventListener("click", () => {
  fileInput.click();
});

uploadDropzone.addEventListener("keydown", (event) => {
  if (event.key === "Enter" || event.key === " ") {
    event.preventDefault();
    fileInput.click();
  }
});

uploadForm.addEventListener("submit", async (event) => {
  event.preventDefault();
  const file = fileInput.files[0];
  if (!file) {
    return;
  }
  const formData = new FormData();
  formData.append("file", file);

  uploadFeedback.textContent = "Processando catálogo...";
  try {
    const result = await requestJson("/api/catalogs/upload", {
      method: "POST",
      body: formData,
    });
    const qualityPercent = Math.round((result.quality_score || 0) * 100);
    uploadFeedback.textContent = `Upload concluído: ${result.items_count} itens | método ${result.extraction_method} | match ${result.template_match_type} | qualidade ${qualityPercent}% | IA ${result.ai_used ? "sim" : "não"}.`;
    await fetchCatalogs();
    state.activeCatalogId = result.catalog_id;
    renderCatalogSelectors();
    await Promise.all([fetchItems(result.catalog_id), fetchObservability(result.catalog_id)]);
    updateStep2State();
    setActiveScreen("workflow-screen");
  } catch (error) {
    uploadFeedback.textContent = "";
    alert(error.message);
  }
});

document.querySelectorAll(".menu-btn").forEach((button) => {
  button.addEventListener("click", () => {
    setActiveScreen(button.dataset.screen);
  });
});

observabilityCatalogSelect.addEventListener("change", async () => {
  const selectedId = Number(observabilityCatalogSelect.value);
  if (!selectedId) {
    state.observabilityRuns = [];
    renderObservability();
    return;
  }
  state.activeCatalogId = selectedId;
  renderCatalogSelectors();
  renderCatalogs();
  await fetchObservability(selectedId);
  updateStep2State();
});

document.getElementById("refresh-catalogs-btn").addEventListener("click", fetchCatalogs);
document.getElementById("refresh-generated-btn").addEventListener("click", fetchGenerated);
document.getElementById("refresh-observability-btn").addEventListener("click", async () => {
  await fetchObservability(state.activeCatalogId);
});

document.getElementById("select-all-btn").addEventListener("click", async () => {
  await Promise.all(
    state.items.map((item) =>
      requestJson(`/api/items/${item.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ selected: true }),
      })
    )
  );
  await fetchItems(state.activeCatalogId);
});

document.getElementById("unselect-all-btn").addEventListener("click", async () => {
  await Promise.all(
    state.items.map((item) =>
      requestJson(`/api/items/${item.id}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ selected: false }),
      })
    )
  );
  await fetchItems(state.activeCatalogId);
});

generateBtn.addEventListener("click", async () => {
  if (!state.activeCatalogId) {
    alert("Selecione um catálogo.");
    return;
  }
  if (!generationOverlay.classList.contains("hidden")) {
    return;
  }
  try {
    setGenerationUi(true, 0, "Criando job de geração...");
    const result = await requestJson(`/api/catalogs/${state.activeCatalogId}/generate`, {
      method: "POST",
    });
    await monitorGenerationJob(result.job_id);
  } catch (error) {
    setGenerationUi(false, 0, "Iniciando processamento...");
    alert(error.message);
  }
});

document.getElementById("open-margin-modal-btn").addEventListener("click", () => {
  if (!state.activeCatalogId) {
    alert("Selecione um catálogo antes de aplicar margem.");
    return;
  }
  marginModal.classList.remove("hidden");
});

document.getElementById("close-margin-modal-btn").addEventListener("click", () => {
  marginModal.classList.add("hidden");
});

document.getElementById("apply-margin-btn").addEventListener("click", async () => {
  const margin = Number(marginInput.value);
  if (Number.isNaN(margin)) {
    alert("Informe um valor válido.");
    return;
  }
  try {
    const result = await requestJson(`/api/catalogs/${state.activeCatalogId}/apply-margin`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        margin_percentage: margin,
        only_selected: onlySelectedInput.checked,
      }),
    });
    marginModal.classList.add("hidden");
    await fetchItems(state.activeCatalogId);
  } catch (error) {
    alert(error.message);
  }
});

Promise.all([fetchCatalogs(), fetchGenerated()]).catch((error) => {
  console.error(error);
});

updateStep2State();
updateUploadButtonState();
