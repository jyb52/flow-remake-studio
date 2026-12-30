let currentProject = null;
let allProjects = [];
let geminiConfigured = false;
let hualunReady = false;

async function refreshHualunStatus(showFeedback = false) {
  try {
    const st = await apiFetch("/api/hualun/status");
    hualunReady = !!st.ready;
    const btn = document.getElementById("hualunConfigBtn");
    if (btn) {
      btn.textContent = hualunReady
        ? `🌐 浏览器操控 Flow: 已就绪${st.flow_project_tab ? ` (${st.flow_project_tab})` : ""}`
        : "🌐 浏览器操控 Flow: 未连接";
      btn.classList.toggle("btn-accent", hualunReady);
      btn.classList.toggle("btn-secondary", !hualunReady);
    }
    const box = document.getElementById("hualunStatusBox");
    if (box) box.textContent = st.message || "";
    if (showFeedback) showToast(st.message || "检测完成");
  } catch (e) {
    hualunReady = false;
    if (showFeedback) showToast("浏览器状态检测失败: " + e.message);
  }
}

async function refreshGeminiStatus() {
  try {
    const st = await apiFetch("/api/gemini/status");
    geminiConfigured = !!st.configured;
    const btn = document.getElementById("apiConfigBtn");
    if (btn) {
      btn.textContent = geminiConfigured
        ? `🔑 Gemini API: 已连接 (${st.key_hint || "OK"})`
        : "🔑 Gemini API: 未配置";
      btn.classList.toggle("btn-accent", geminiConfigured);
      btn.classList.toggle("btn-secondary", !geminiConfigured);
    }
  } catch (_) {}
}

const TRANSITION_OPTIONS = [
  { value: "hard_cut", label: "卡点硬切 (Hard Cut)" },
  { value: "whip_pan_left", label: "左甩镜转场 (Whip Pan Left)" },
  { value: "whip_pan_right", label: "右甩镜转场 (Whip Pan Right)" },
  { value: "whip_pan_up", label: "上甩镜转场 (Whip Pan Up)" },
  { value: "whip_pan_down", label: "下甩镜转场 (Whip Pan Down)" },
  { value: "zoom_in_burst", label: "急推变焦转场 (Zoom-In Burst)" },
  { value: "zoom_out_burst", label: "急拉变焦转场 (Zoom-Out Burst)" },
  { value: "fade_black", label: "黑屏/遮挡转场 (Fade Black)" },
  { value: "flash_white", label: "闪白变装转场 (Flash White)" },
  { value: "cross_dissolve", label: "叠化转场 (Cross Dissolve)" },
];

function fileUrl(relPath) {
  if (!currentProject || !relPath) return "";
  return `/api/projects/${currentProject.project_id}/files/${relPath}?t=${Date.now()}`;
}

function showToast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(window.__toastTimer);
  window.__toastTimer = setTimeout(() => el.classList.add("hidden"), 3200);
}

function setLoading(show, text = "正在处理中...") {
  const ov = document.getElementById("loadingOverlay");
  document.getElementById("loadingText").textContent = text;
  ov.classList.toggle("hidden", !show);
}

async function apiFetch(url, options = {}) {
  const res = await fetch(url, options);
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const err = await res.json();
      detail = err.detail || JSON.stringify(err);
    } catch (_) {}
    throw new Error(detail);
  }
  return res.json();
}

function goToStep(stepNum) {
  document.querySelectorAll(".step-tab").forEach((b) => {
    b.classList.toggle("active", Number(b.dataset.step) === stepNum);
  });
  document.querySelectorAll(".step-panel").forEach((p) => {
    p.classList.toggle("active", p.id === `step-${stepNum}`);
  });
}

function copyText(text, label = "提示词") {
  navigator.clipboard.writeText(text).then(
    () => showToast(`已复制${label}，可直接粘贴到 Google Flow！`),
    () => showToast("复制失败，请手动选中复制")
  );
}

// ───────────────────── Project Init & Switching ─────────────────────

async function refreshProjects(selectId = null) {
  allProjects = await apiFetch("/api/projects");
  if (allProjects.length === 0) {
    const fd = new FormData();
    fd.append("name", "穿搭带货复刻 #1");
    const created = await apiFetch("/api/projects", { method: "POST", body: fd });
    allProjects = [created];
  }
  const sel = document.getElementById("projectSelect");
  sel.innerHTML = allProjects
    .map((p) => `<option value="${p.project_id}">${p.name} (${p.shots.length}镜)</option>`)
    .join("");

  const targetId = selectId || (currentProject && currentProject.project_id) || allProjects[0].project_id;
  sel.value = targetId;
  await loadProjectById(sel.value);
}

async function loadProjectById(projectId) {
  currentProject = await apiFetch(`/api/projects/${projectId}`);
  renderAll();
}

function renderAll() {
  if (!currentProject) return;
  renderStep1();
  renderStep2();
  renderStep3();
  renderStep4();
}

// ───────────────────── Step 1 Render ─────────────────────

function renderStep1() {
  const p = currentProject;
  document.getElementById("cutSensitivity").value = p.cut_sensitivity;
  document.getElementById("sensValue").textContent = p.cut_sensitivity.toFixed(2);
  document.getElementById("minShotSec").value = p.min_shot_sec;
  document.getElementById("minShotValue").textContent = p.min_shot_sec.toFixed(1);

  const previewWrap = document.getElementById("sourcePreviewWrap");
  if (p.source_video_path && p.video_meta) {
    previewWrap.classList.remove("hidden");
    const player = document.getElementById("sourceVideoPlayer");
    const srcUrl = fileUrl(p.source_video_path);
    if (player.dataset.loaded !== p.source_video_path) {
      player.src = srcUrl;
      player.dataset.loaded = p.source_video_path;
    }
    const m = p.video_meta;
    document.getElementById("sourceMetaPills").innerHTML = `
      <span class="pill">文件: ${m.filename}</span>
      <span class="pill">分辨率: ${m.width}×${m.height}</span>
      <span class="pill">帧率: ${m.fps} fps</span>
      <span class="pill">总时长: ${m.duration_sec}s</span>
      <span class="pill">原声音轨: ${m.has_audio ? "✅ 已无损提取" : "无音频"}</span>
    `;
  } else {
    previewWrap.classList.add("hidden");
  }

  document.getElementById("shotCountBadge").textContent = `共 ${p.shots.length} 个镜头`;
  const container = document.getElementById("timelineContainer");
  if (!p.shots.length) {
    container.innerHTML = `<div class="empty-state">请先上传一条参考原视频开始第 1 步分析</div>`;
    return;
  }

  container.innerHTML = p.shots
    .map((s) => {
      const bars = (s.camera.speed_profile || [])
        .map((v) => `<div class="speed-bar" style="height:${Math.max(4, Math.round(v * 24))}px"></div>`)
        .join("");

      let transHtml = `<div class="transition-editor"><label>片尾结束</label><div class="hint">最后一个镜头</div></div>`;
      if (s.transition_out) {
        const opts = TRANSITION_OPTIONS.map(
          (o) => `<option value="${o.value}" ${o.value === s.transition_out.transition_type ? "selected" : ""}>${o.label}</option>`
        ).join("");
        transHtml = `
          <div class="transition-editor">
            <label>衔接下一镜转场（置信度 ${Math.round(s.transition_out.confidence * 100)}%）</label>
            <select onchange="updateShotTransition('${s.shot_id}', this.value, null)">${opts}</select>
            <div class="hint">时长(ms)：
              <input type="number" min="0" max="800" step="20" style="width:72px;padding:3px 6px"
                value="${s.transition_out.duration_ms}"
                onchange="updateShotTransition('${s.shot_id}', null, Number(this.value))" />
            </div>
          </div>
        `;
      }

      return `
        <div class="timeline-row">
          <div class="thumb-pair">
            <img src="${fileUrl(s.start_frame_path)}" alt="首帧" title="首帧" />
            <img src="${fileUrl(s.end_frame_path)}" alt="尾帧" title="尾帧" />
          </div>
          <div>
            <div class="shot-meta-title">
              <span>镜头 ${String(s.index).padStart(2, "0")} (${s.shot_id})</span>
              <span class="badge">${s.start_sec.toFixed(2)}s → ${s.end_sec.toFixed(2)}s · ${s.duration_sec.toFixed(2)}s</span>
              <span class="badge badge-pass">🎥 ${s.camera.motion_label_zh}</span>
            </div>
            <div class="shot-meta-sub">
              光流均值: ${s.camera.mean_magnitude} | 缩放散度: ${s.camera.mean_zoom} | 抖动指数: ${s.camera.shake_score}
            </div>
            <div class="speed-bars" title="镜头运动速率曲线">${bars}</div>
          </div>
          ${transHtml}
        </div>
      `;
    })
    .join("");
}

async function updateShotTransition(shotId, tType, durMs) {
  const payload = {};
  if (tType !== null) payload.transition_type = tType;
  if (durMs !== null && !Number.isNaN(durMs)) payload.transition_duration_ms = durMs;
  currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/shots/${shotId}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  showToast(`已更新 ${shotId} 转场设置`);
  renderAll();
}

// ───────────────────── Step 2 Render ─────────────────────

function renderStep2() {
  const p = currentProject;
  const a = p.assets;
  document.getElementById("assetCategory").value = a.category;
  document.getElementById("modelDesc").value = a.model_desc;
  document.getElementById("garmentDesc").value = a.garment_desc;
  document.getElementById("backgroundDesc").value = a.background_desc;

  const assetMap = {
    model: a.model_image_path,
    garment_front: a.garment_front_path,
    garment_back: a.garment_back_path,
    product_detail: a.product_detail_path,
    background: a.background_image_path,
    three_view_sheet: a.three_view_sheet_path,
    six_angle_sheet: a.six_angle_sheet_path,
    identity_board: a.identity_board_path,
  };
  Object.entries(assetMap).forEach(([key, rel]) => {
    const el = document.getElementById(`preview-${key}`);
    if (!el) return;
    if (rel) {
      el.innerHTML = `<img src="${fileUrl(rel)}" alt="${key}" />`;
    } else if (key === "identity_board") {
      el.innerHTML = "拥有任意 2 张后自动合成";
    } else if (key === "three_view_sheet" || key === "six_angle_sheet") {
      el.innerHTML = "待生成或上传";
    } else {
      el.innerHTML = "点击上传图片";
    }
  });

  const boardDl = document.getElementById("downloadIdentityBoardLink");
  if (boardDl) {
    if (a.identity_board_path) {
      boardDl.href = fileUrl(a.identity_board_path);
      boardDl.classList.remove("hidden");
    } else {
      boardDl.classList.add("hidden");
    }
  }

  renderLooksPool();

  const list = document.getElementById("step2ShotList");
  if (!p.shots.length) {
    list.innerHTML = `<div class="empty-state">请先在第 1 步上传并拆解原视频</div>`;
    return;
  }

  const looks = p.looks || [];
  list.innerHTML = p.shots
    .map((s) => {
      const lookOptions = [
        `<option value="" ${!s.look_id ? "selected" : ""}>主穿搭素材（默认）</option>`,
        ...looks.map(
          (lk) =>
            `<option value="${lk.look_id}" ${s.look_id === lk.look_id ? "selected" : ""}>👗 ${escapeHtml(lk.name)}${lk.tryon_image_path ? " (已试穿)" : ""}</option>`
        ),
      ].join("");

      return `
      <div class="shot-card">
        <div class="shot-card-top">
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <strong>镜头 ${String(s.index).padStart(2, "0")} (${s.shot_id})</strong>
            <span class="badge">${s.duration_sec.toFixed(2)}s · ${s.camera.motion_label_zh}</span>
            ${looks.length ? `<label style="display:inline-flex;align-items:center;gap:4px;font-size:12px;">绑定造型：<select onchange="updateShotLook('${s.shot_id}', this.value)" style="padding:3px 6px;font-size:12px;">${lookOptions}</select></label>` : ""}
          </div>
          <div class="inline-actions">
            <a class="btn btn-secondary btn-sm" href="${fileUrl(s.start_frame_path)}" download="${s.shot_id}_start.png">⬇️ 下载原片首帧</a>
            <a class="btn btn-secondary btn-sm" href="${fileUrl(s.end_frame_path)}" download="${s.shot_id}_end.png">⬇️ 下载原片尾帧</a>
          </div>
        </div>
        <div class="shot-card-grid">
          <div class="frame-compare">
            <div class="frame-box">
              <img src="${fileUrl(s.start_frame_path)}" alt="原片首帧" />
              <div class="cap"><span>原片首帧</span></div>
            </div>
            <div class="frame-box">
              ${s.edited_start_frame_path
                ? `<img src="${fileUrl(s.edited_start_frame_path)}" alt="改后首帧" />`
                : `<div style="height:160px;display:flex;align-items:center;justify-content:center;color:#64748b;font-size:12px;">待上传 Nano Banana 改后首帧</div>`}
              <div class="cap">
                <span>改后首帧</span>
                <label class="btn btn-primary btn-sm" style="cursor:pointer;">
                  上传
                  <input type="file" accept="image/*" hidden onchange="uploadEditedFrame('${s.shot_id}', 'start', this.files[0])" />
                </label>
              </div>
            </div>
          </div>
          <div>
            <div class="prompt-zh-note">${escapeHtml(s.keyframe_prompt_zh)}</div>
            <textarea class="prompt-area" id="kf-prompt-${s.shot_id}">${escapeHtml(s.keyframe_prompt_en)}</textarea>
            <div class="inline-actions" style="flex-wrap:wrap;">
              <button class="btn btn-primary btn-sm" onclick="hualunEditFrame('${s.shot_id}', 'start')">🌐 浏览器操控 Flow 改首帧</button>
              <button class="btn btn-secondary btn-sm" onclick="apiEditFrame('${s.shot_id}', 'start')">✨ API 改首帧</button>
              <button class="btn btn-accent btn-sm" onclick="copyText(document.getElementById('kf-prompt-${s.shot_id}').value, 'Nano Banana 改图提示词')">📋 复制 Nano Banana 提示词</button>
              <button class="btn btn-secondary btn-sm" onclick="savePromptEdit('${s.shot_id}', 'keyframe')">保存修改</button>
              <label class="btn btn-secondary btn-sm" style="cursor:pointer;">
                ${s.edited_end_frame_path ? "✅ 已传改后尾帧（更换）" : "+ 可选：上传改后尾帧"}
                <input type="file" accept="image/*" hidden onchange="uploadEditedFrame('${s.shot_id}', 'end', this.files[0])" />
              </label>
            </div>
          </div>
        </div>
      </div>
    `;
    })
    .join("");
}

function renderLooksPool() {
  const looks = currentProject?.looks || [];
  const badge = document.getElementById("looksCountBadge");
  if (badge) badge.textContent = `共 ${looks.length} 套造型`;
  const wrap = document.getElementById("looksContainer");
  if (!wrap) return;
  if (!looks.length) {
    wrap.innerHTML = `<div class="empty-state" style="padding:18px;">暂无多套变装造型（单套穿搭可跳过；要做「睡衣→多套雪地穿搭」变装合集，点右上角「+ 添加一套穿搭造型」）</div>`;
    return;
  }

  wrap.innerHTML = looks
    .map((lk) => `
      <div class="shot-card">
        <div class="shot-card-top">
          <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
            <strong>👗 ${escapeHtml(lk.name)}</strong>
            <span class="badge badge-muted">${lk.look_id}</span>
            <label style="display:inline-flex;align-items:center;gap:4px;font-size:12px;cursor:pointer;">
              <input type="checkbox" ${lk.qa_verified ? "checked" : ""} onchange="updateLookField('${lk.look_id}', { qa_verified: this.checked })" />
              ${lk.qa_verified ? "✅ 已核对版型/配饰/五官" : "待核对版型/配饰/五官"}
            </label>
          </div>
          <div class="inline-actions">
            <button type="button" class="btn btn-primary btn-sm" onclick="hualunGenerateLookTryOn('${lk.look_id}')">🌐 Flow 生成白底全身试穿图</button>
            <button type="button" class="btn btn-secondary btn-sm" onclick="copyLookTryOnPrompt('${lk.look_id}')">📋 复制试穿提示词</button>
            <button type="button" class="btn btn-secondary btn-sm" onclick="deleteOutfitLook('${lk.look_id}')">🗑️ 删除</button>
          </div>
        </div>
        <div class="grid-3" style="margin-bottom:10px;">
          <div class="frame-box" style="padding:8px;">
            <div style="font-size:12px;margin-bottom:4px;">① 服装白底平铺套图（衣/裤/鞋/包/帽）</div>
            <div class="asset-preview" style="height:140px;">${lk.garment_image_path ? `<img src="${fileUrl(lk.garment_image_path)}" />` : "点击下方上传"}</div>
            <label class="btn btn-secondary btn-sm full-width" style="margin-top:6px;cursor:pointer;text-align:center;">上传服装白底图<input type="file" accept="image/*" hidden onchange="uploadLookAsset('${lk.look_id}', 'garment', this.files[0])" /></label>
          </div>
          <div class="frame-box" style="padding:8px;">
            <div style="font-size:12px;margin-bottom:4px;">② 白底全身试穿上身效果图</div>
            <div class="asset-preview" style="height:140px;">${lk.tryon_image_path ? `<img src="${fileUrl(lk.tryon_image_path)}" />` : "点击右上角 Flow 生成或上传"}</div>
            <label class="btn btn-secondary btn-sm full-width" style="margin-top:6px;cursor:pointer;text-align:center;">手动上传试穿图<input type="file" accept="image/*" hidden onchange="uploadLookAsset('${lk.look_id}', 'tryon', this.files[0])" /></label>
          </div>
          <div class="frame-box" style="padding:8px;">
            <div style="font-size:12px;margin-bottom:4px;">③ 干净实景背景图（无水印/进度条）</div>
            <div class="asset-preview" style="height:140px;">${lk.background_image_path ? `<img src="${fileUrl(lk.background_image_path)}" />` : "点击下方上传"}</div>
            <label class="btn btn-secondary btn-sm full-width" style="margin-top:6px;cursor:pointer;text-align:center;">上传干净背景图<input type="file" accept="image/*" hidden onchange="uploadLookAsset('${lk.look_id}', 'background', this.files[0])" /></label>
          </div>
        </div>
        <div class="grid-3">
          <div class="form-group" style="margin-bottom:0;">
            <label>造型名称</label>
            <input type="text" value="${escapeHtml(lk.name)}" onblur="updateLookField('${lk.look_id}', { name: this.value })" />
          </div>
          <div class="form-group" style="margin-bottom:0;">
            <label>服装与配饰细节（鞋/包/帽/饰品）</label>
            <input type="text" value="${escapeHtml(lk.garment_desc)}" placeholder="如：粉色缎面蕾丝睡衣+珍珠耳钉+白色人字拖" onblur="updateLookField('${lk.look_id}', { garment_desc: this.value })" />
          </div>
          <div class="form-group" style="margin-bottom:0;">
            <label>对应实景背景描述</label>
            <input type="text" value="${escapeHtml(lk.background_desc)}" placeholder="如：覆雪木屋咖啡馆前雪地、晴天蓝天飘雪" onblur="updateLookField('${lk.look_id}', { background_desc: this.value })" />
          </div>
        </div>
      </div>
    `)
    .join("");
}

async function uploadDirectAsset(assetType, file) {
  if (!file || !currentProject) return;
  setLoading(true, `正在上传 ${assetType}...`);
  try {
    const fd = new FormData();
    fd.append("asset_type", assetType);
    fd.append("file", file);
    currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/assets/upload`, {
      method: "POST",
      body: fd,
    });
    showToast("素材已上传并自动刷新身份板与提示词！");
    renderAll();
  } catch (e) {
    showToast("上传失败: " + e.message);
  } finally {
    setLoading(false);
  }
}

function copyIdentityPrompt(sheetType) {
  if (!currentProject) return;
  const txt = sheetType === "six_angle"
    ? currentProject.identity_six_angle_prompt_en
    : currentProject.identity_three_view_prompt_en;
  copyText(txt || "", sheetType === "six_angle" ? "六角度身份板提示词" : "白底三视图提示词");
}

async function hualunGenerateIdentitySheet(sheetType) {
  if (!hualunReady) {
    window.openHualunModal && window.openHualunModal();
    showToast("请先双击 launch_chrome_for_flow.bat 启动并登录 Chrome/Edge");
    return;
  }
  const model = document.getElementById("hualunImageModel")?.value || "Nano Banana 3";
  const maxCredits = Number(document.getElementById("hualunMaxImgCredits")?.value || 20);
  const label = sheetType === "six_angle" ? "六角度身份板 (4:3)" : "白底三视图 (3:4)";
  setLoading(true, `正在通过本机浏览器操控 Google Flow (${model}) 生成「${label}」并自动合成三合一身份板...`);
  try {
    const res = await apiFetch(`/api/projects/${currentProject.project_id}/identity/hualun-generate`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ sheet_type: sheetType, model, max_credits: maxCredits, own_media: true }),
    });
    currentProject = res.project || res;
    showToast(`🧬 「${label}」生成完成（消耗 ${res.credits ?? 0} 点）！`);
    renderAll();
  } catch (e) {
    showToast(`生成${label}中断: ` + e.message);
  } finally {
    setLoading(false);
  }
}

async function addOutfitLook() {
  if (!currentProject) return;
  const idx = (currentProject.looks?.length || 0) + 1;
  const res = await apiFetch(`/api/projects/${currentProject.project_id}/looks`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ name: `造型 ${idx}` }),
  });
  currentProject = res.project || currentProject;
  showToast(`已添加「造型 ${idx}」`);
  renderAll();
}

async function updateLookField(lookId, payload) {
  if (!currentProject) return;
  currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/looks/${lookId}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  renderAll();
}

async function deleteOutfitLook(lookId) {
  if (!currentProject) return;
  currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/looks/${lookId}`, {
    method: "DELETE",
  });
  showToast("已删除该套穿搭造型");
  renderAll();
}

async function uploadLookAsset(lookId, role, file) {
  if (!file || !currentProject) return;
  setLoading(true, `正在上传 ${lookId} 的 ${role} 图片...`);
  try {
    const fd = new FormData();
    fd.append("asset_role", role);
    fd.append("file", file);
    currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/looks/${lookId}/upload`, {
      method: "POST",
      body: fd,
    });
    showToast("造型素材已保存并刷新提示词！");
    renderAll();
  } catch (e) {
    showToast("上传失败: " + e.message);
  } finally {
    setLoading(false);
  }
}

function copyLookTryOnPrompt(lookId) {
  const lk = (currentProject?.looks || []).find((x) => x.look_id === lookId);
  if (!lk) return;
  copyText(lk.tryon_prompt_en || "", `${lk.name} 白底上身试穿提示词`);
}

async function hualunGenerateLookTryOn(lookId) {
  if (!hualunReady) {
    window.openHualunModal && window.openHualunModal();
    showToast("请先双击 launch_chrome_for_flow.bat 启动并登录 Chrome/Edge");
    return;
  }
  const model = document.getElementById("hualunImageModel")?.value || "Nano Banana 3";
  const maxCredits = Number(document.getElementById("hualunMaxImgCredits")?.value || 20);
  setLoading(true, `正在连线 [模特图 + 三视图 + 六角度身份板 + 服装图] 调 Flow 生成 ${lookId} 白底全身试穿图...`);
  try {
    const res = await apiFetch(`/api/projects/${currentProject.project_id}/looks/${lookId}/hualun-tryon`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ model, max_credits: maxCredits, own_media: true }),
    });
    currentProject = res.project || res;
    showToast(`👗 ${lookId} 白底全身试穿图生成完成（消耗 ${res.credits ?? 0} 点），请核对版型/配饰/五官！`);
    renderAll();
  } catch (e) {
    showToast("生成试穿图中断: " + e.message);
  } finally {
    setLoading(false);
  }
}

async function updateShotLook(shotId, lookId) {
  if (!currentProject) return;
  currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/shots/${shotId}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ look_id: lookId }),
  });
  showToast(`已更新 ${shotId} 绑定穿搭并刷新提示词`);
  renderAll();
}

async function hualunEditFrame(shotId, role = "start") {
  if (!hualunReady) {
    window.openHualunModal && window.openHualunModal();
    showToast("请先双击 launch_chrome_for_flow.bat 启动并登录 Chrome/Edge");
    return;
  }
  const model = document.getElementById("hualunImageModel")?.value || "Nano Banana 3";
  const maxCredits = Number(document.getElementById("hualunMaxImgCredits")?.value || 20);
  setLoading(true, `正在通过本机浏览器操控 Google Flow (${model}) 改 ${shotId} 首帧（已开启 ${maxCredits} 点上限锁）...`);
  try {
    const res = await apiFetch(`/api/projects/${currentProject.project_id}/shots/${shotId}/hualun-edit-frame`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ frame_role: role, model, max_credits: maxCredits, own_media: true }),
    });
    currentProject = res.project || res;
    showToast(`🌐 ${shotId} 浏览器改首帧完成（消耗 ${res.credits ?? 0} 点）！`);
    renderAll();
  } catch (e) {
    showToast("浏览器改首帧中断: " + e.message);
  } finally {
    setLoading(false);
  }
}

async function apiEditFrame(shotId, role = "start") {
  if (!geminiConfigured) {
    document.getElementById("apiModal").classList.remove("hidden");
    showToast("请先配置 Gemini API Key");
    return;
  }
  const imageModel = document.getElementById("apiImageModel").value;
  setLoading(true, `正在调用 ${imageModel} 为 ${shotId} 生成人景全换首帧（约需 15-30 秒）...`);
  try {
    currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/shots/${shotId}/api-edit-frame`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ frame_role: role, image_model: imageModel, image_size: "2K" }),
    });
    showToast(`✨ ${shotId} 改后首帧生成完成！`);
    renderAll();
  } catch (e) {
    showToast("API 改帧失败: " + e.message);
  } finally {
    setLoading(false);
  }
}

async function uploadEditedFrame(shotId, role, file) {
  if (!file) return;
  setLoading(true, `正在上传 ${shotId} 改后关键帧...`);
  try {
    const fd = new FormData();
    fd.append("frame_role", role);
    fd.append("file", file);
    currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/shots/${shotId}/edited-frame`, {
      method: "POST",
      body: fd,
    });
    showToast(`已保存 ${shotId} 改后${role === "start" ? "首帧" : "尾帧"}`);
    renderAll();
  } catch (e) {
    showToast("上传失败: " + e.message);
  } finally {
    setLoading(false);
  }
}

// ───────────────────── Step 3 Render ─────────────────────

function renderStep3() {
  const p = currentProject;
  const doneCount = p.shots.filter((s) => s.generated_clip_path).length;
  document.getElementById("flowProgressBadge").textContent = `已回传 ${doneCount} / ${p.shots.length} 个镜头`;

  const depthBadge = document.getElementById("depthEngineBadge");
  const depthBox = document.getElementById("depthPreviewBox");
  if (depthBadge && depthBox) {
    if (p.depth_full_video_path) {
      depthBadge.textContent = `已就绪 · ${p.depth_engine_used || "Depth Map"}`;
      depthBadge.className = "badge badge-pass";
      depthBox.innerHTML = `<video src="${fileUrl(p.depth_full_video_path)}" controls muted loop playsinline style="max-height:200px;width:100%;border-radius:8px;background:#000;"></video>`;
    } else {
      depthBadge.textContent = "未提取";
      depthBadge.className = "badge badge-muted";
      depthBox.innerHTML = "点击上方「🖤 一键提取深度黑白视频」生成全片与所有分镜的黑白深度动作视频";
    }
  }

  const scriptArea = document.getElementById("recombinedScriptArea");
  if (scriptArea) {
    scriptArea.value = p.structured_breakdown_recombined || "";
  }

  const dlLink = document.getElementById("downloadPackLink");
  if (p.task_pack_zip_path) {
    dlLink.href = fileUrl(p.task_pack_zip_path);
    dlLink.classList.remove("hidden");
  } else {
    dlLink.classList.add("hidden");
  }

  const list = document.getElementById("step3ShotList");
  if (!p.shots.length) {
    list.innerHTML = `<div class="empty-state">请先在第 1 步上传并拆解原视频</div>`;
    return;
  }

  list.innerHTML = p.shots
    .map((s) => {
      const qaBadge = s.qa && s.qa.checked
        ? `<span class="badge ${s.qa.passed ? "badge-pass" : "badge-warn"}">运镜还原 ${s.qa.camera_fidelity_score}分 · 锚点一致 ${s.qa.visual_anchor_score}分</span>`
        : `<span class="badge badge-muted">待生成/回传</span>`;
      const lookObj = (p.looks || []).find((lk) => lk.look_id === s.look_id);
      const lookBadge = lookObj ? `<span class="badge">👗 ${escapeHtml(lookObj.name)}</span>` : "";

      return `
        <div class="shot-card">
          <div class="shot-card-top">
            <div style="display:flex;gap:8px;align-items:center;flex-wrap:wrap;">
              <strong>镜头 ${String(s.index).padStart(2, "0")} (${s.shot_id})</strong>
              <span class="badge">推荐：${s.recommended_flow_model} · ${s.recommended_flow_duration}s</span>
              ${lookBadge}
              ${qaBadge}
            </div>
            <div class="inline-actions" style="flex-wrap:wrap;">
              ${s.depth_clip_path
                ? `<a class="btn btn-accent btn-sm" href="${fileUrl(s.depth_clip_path)}" download="${s.shot_id}_depth_flow_input.mp4">🖤 下载深度黑白片 (${s.flow_input_duration_sec || s.recommended_flow_duration}s)</a>`
                : ""}
              ${s.flow_input_clip_path
                ? `<a class="btn btn-secondary btn-sm" href="${fileUrl(s.flow_input_clip_path)}" download="${s.shot_id}_flow_input.mp4">⬇️ 下载 Flow 整秒原片 (${s.flow_input_duration_sec}s)</a>`
                : `<a class="btn btn-secondary btn-sm" href="${fileUrl(s.clip_path)}" download="${s.shot_id}.mp4">⬇️ 下载原单镜头</a>`}
              ${s.edited_start_frame_path
                ? `<a class="btn btn-secondary btn-sm" href="${fileUrl(s.edited_start_frame_path)}" download="${s.shot_id}_edited_start.png">⬇️ 下载改后首帧</a>`
                : ""}
            </div>
          </div>

          <div class="shot-card-grid">
            <div class="frame-compare">
              <div class="frame-box">
                <video src="${fileUrl(s.depth_clip_path || s.clip_path)}" controls muted loop playsinline></video>
                <div class="cap"><span>${s.depth_clip_path ? "🖤 深度黑白动作参考" : `原镜头 (${s.duration_sec.toFixed(1)}s)`}</span></div>
              </div>
              <div class="frame-box">
                ${s.generated_clip_path
                  ? `<video src="${fileUrl(s.generated_clip_path)}" controls muted loop playsinline></video>`
                  : `<div style="height:160px;display:flex;align-items:center;justify-content:center;color:#64748b;font-size:12px;padding:8px;">点击右侧「🖤 深度黑白模式」<br/>或在 Flow 生成后回传 MP4</div>`}
                <div class="cap">
                  <span>Flow / API 结果</span>
                  <label class="btn btn-secondary btn-sm" style="cursor:pointer;">
                    ${s.generated_clip_path ? "更换" : "回传 MP4"}
                    <input type="file" accept="video/*" hidden onchange="uploadFlowOutput('${s.shot_id}', this.files[0])" />
                  </label>
                </div>
              </div>
            </div>

            <div>
              <div class="prompt-zh-note">${escapeHtml(s.flow_depth_prompt_zh || s.flow_prompt_zh)}</div>
              <textarea class="prompt-area" id="flow-prompt-${s.shot_id}">${escapeHtml(s.flow_depth_prompt_en || s.flow_prompt_en)}</textarea>
              <div class="inline-actions" style="flex-wrap:wrap;">
                <button class="btn btn-accent btn-sm" onclick="hualunGenerateShotVideo('${s.shot_id}', 'depth')" title="上传纯黑白深度动作视频+试穿/首帧+干净背景+三合一身份板，不含原博主脸，0名人拦截且100%锁舞步">🖤 浏览器深度黑白模式（防名人拦截·推荐）</button>
                <button class="btn btn-primary btn-sm" onclick="hualunGenerateShotVideo('${s.shot_id}', 'ingredients')">🌐 浏览器原片模式</button>
                <button class="btn btn-secondary btn-sm" onclick="hualunGenerateShotVideo('${s.shot_id}', 'ingredients', true)" title="Pass 1 先换人衣留原背景锁运镜 -> Pass 2 再换背景">⚡ Two-Pass 极致锁定</button>
                <button class="btn btn-secondary btn-sm" onclick="hualunGenerateShotVideo('${s.shot_id}', 'frames')" title="不传任何视频，仅用改好首帧/尾帧生成">🎞️ 首尾帧模式</button>
                <button class="btn btn-secondary btn-sm" onclick="copyText(document.getElementById('flow-prompt-${s.shot_id}').value, '深度锁定提示词')">📋 复制深度锁定提示词</button>
                <button class="btn btn-secondary btn-sm" onclick="copyShotRawPrompt('${s.shot_id}')">📋 复制原片编辑词</button>
                ${s.flow_pass1_prompt_en ? `<button class="btn btn-secondary btn-sm" onclick="copyShotTwoPass('${s.shot_id}', 1)">🔒 Pass 1 词</button>` : ""}
                ${s.flow_pass2_prompt_en ? `<button class="btn btn-secondary btn-sm" onclick="copyShotTwoPass('${s.shot_id}', 2)">🌆 Pass 2 词</button>` : ""}
                <button class="btn btn-secondary btn-sm" onclick="apiGenerateShotVideo('${s.shot_id}')">🎬 API 生成</button>
                <button class="btn btn-secondary btn-sm" onclick="savePromptEdit('${s.shot_id}', 'depth')">保存修改</button>
              </div>
            </div>
          </div>
        </div>
      `;
    })
    .join("");
}

function copyShotRawPrompt(shotId) {
  const s = (currentProject?.shots || []).find((x) => x.shot_id === shotId);
  if (!s) return;
  copyText(s.flow_prompt_en || "", "原片原地编辑提示词");
}

function copyShotTwoPass(shotId, passNum) {
  const s = (currentProject?.shots || []).find((x) => x.shot_id === shotId);
  if (!s) return;
  const txt = passNum === 1 ? s.flow_pass1_prompt_en : s.flow_pass2_prompt_en;
  copyText(txt || "", passNum === 1 ? "两步锁定法 Pass 1 提示词" : "两步锁定法 Pass 2 提示词");
}

async function extractDepthVideos() {
  if (!currentProject) return;
  setLoading(true, "正在提取全片与全部分镜的深度黑白动作视频（首次使用会自动缓存 Depth Anything V2 Small ONNX 模型，约 10-40 秒）...");
  try {
    const res = await apiFetch(`/api/projects/${currentProject.project_id}/extract-depth`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ allow_download: true, infer_stride: 2 }),
    });
    currentProject = res.project || currentProject;
    showToast(`🖤 深度黑白视频提取完成（引擎：${res.engine}，共处理 ${res.shot_count} 个分镜）！`);
    renderAll();
  } catch (e) {
    showToast("提取深度视频失败: " + e.message);
  } finally {
    setLoading(false);
  }
}

async function recombineStructuredScript() {
  if (!currentProject) return;
  setLoading(true, "正在执行 4 段式结构化视频解析并按你的新模特/多套穿搭/干净背景自动重组提示词...");
  try {
    const res = await apiFetch(`/api/projects/${currentProject.project_id}/recombine-script`, {
      method: "POST",
    });
    currentProject = res.project || currentProject;
    showToast(`🧠 4 段式重组脚本已生成（引擎：${res.engine}，更新 ${res.shots_updated} 个镜头）！`);
    renderAll();
  } catch (e) {
    showToast("脚本重组失败: " + e.message);
  } finally {
    setLoading(false);
  }
}

async function hualunGenerateShotVideo(shotId, mode = "depth", twoPass = false) {
  if (!hualunReady) {
    window.openHualunModal && window.openHualunModal();
    showToast("请先双击 launch_chrome_for_flow.bat 启动并登录 Chrome/Edge");
    return;
  }
  const resolution = document.getElementById("hualunVideoRes")?.value || "360";
  const outputResolution = document.getElementById("hualunOutRes")?.value || "720";
  const maxCredits = Number(document.getElementById("hualunMaxVidCredits")?.value || 60);
  const modeLabel = mode === "depth"
    ? "🖤 深度黑白锁定模式"
    : (mode === "frames" ? "🎞️ 首尾帧安全模式" : (twoPass ? "⚡ Two-Pass 极致锁定模式" : "🌐 原片原地编辑模式"));
  setLoading(true, `正在通过本机浏览器操控 Google Flow（${modeLabel}）生成 ${shotId}（${resolution}p → ${outputResolution}p，点数上限 ${maxCredits}）...`);
  try {
    const res = await apiFetch(`/api/projects/${currentProject.project_id}/shots/${shotId}/hualun-generate-video`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        model: "Omni 1.2 Flash",
        mode,
        two_pass: twoPass,
        resolution,
        output_resolution: outputResolution,
        max_credits: maxCredits,
        own_media: true,
        run_vlm_qa: true,
      }),
    });
    currentProject = res.project || res;
    showToast(`🌐 ${shotId} 浏览器生成与自动质检完成（消耗 ${res.credits ?? 0} 点）！`);
    renderAll();
  } catch (e) {
    showToast("浏览器操控 Flow 中断: " + e.message);
  } finally {
    setLoading(false);
  }
}

async function apiGenerateShotVideo(shotId) {
  if (!geminiConfigured) {
    document.getElementById("apiModal").classList.remove("hidden");
    showToast("请先配置 Gemini API Key");
    return;
  }
  const res = document.getElementById("apiVideoResolution").value;
  setLoading(true, `正在调用 Gemini Omni 1.2 Flash (${res}) 生成 ${shotId} 并自动质检（约需 1-3 分钟）...`);
  try {
    currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/shots/${shotId}/api-generate-video`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ resolution: res, run_vlm_qa: true }),
    });
    showToast(`🎬 ${shotId} 生成与自动质检完成！`);
    renderAll();
  } catch (e) {
    showToast("API 生成失败: " + e.message);
  } finally {
    setLoading(false);
  }
}

async function savePromptEdit(shotId, kind) {
  let payload;
  if (kind === "keyframe") {
    payload = { keyframe_prompt_en: document.getElementById(`kf-prompt-${shotId}`).value };
  } else if (kind === "depth") {
    payload = { flow_depth_prompt_en: document.getElementById(`flow-prompt-${shotId}`).value };
  } else {
    payload = { flow_prompt_en: document.getElementById(`flow-prompt-${shotId}`).value };
  }
  currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/shots/${shotId}`, {
    method: "PUT",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  showToast(`已保存 ${shotId} 提示词`);
}

async function uploadFlowOutput(shotId, file) {
  if (!file) return;
  setLoading(true, `正在上传 ${shotId} 并自动执行光流运镜质检...`);
  try {
    const fd = new FormData();
    fd.append("file", file);
    currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/shots/${shotId}/flow-output`, {
      method: "POST",
      body: fd,
    });
    showToast(`${shotId} 已回传并完成自动质检！`);
    renderAll();
  } catch (e) {
    showToast("回传失败: " + e.message);
  } finally {
    setLoading(false);
  }
}

// ───────────────────── Step 4 Render ─────────────────────

function renderStep4() {
  const p = currentProject;
  const rs = p.render_settings;
  document.getElementById("renderAudioMode").value = rs.audio_mode;
  document.getElementById("renderTimingMode").value = rs.timing_mode || "motion_dtw";
  const lockCamEl = document.getElementById("renderLockCamera");
  if (lockCamEl) lockCamEl.checked = rs.lock_camera_trajectory !== false;
  document.getElementById("renderFps").value = String(rs.target_fps);
  document.getElementById("renderPreserveTransitions").checked = rs.preserve_transitions;
  document.getElementById("renderSideBySide").checked = rs.add_side_by_side;

  const qaWrap = document.getElementById("qaTableContainer");
  if (!p.shots.length) {
    qaWrap.innerHTML = `<div class="empty-state">暂无分镜数据</div>`;
  } else {
    qaWrap.innerHTML = `
      <table class="qa-table">
        <thead>
          <tr>
            <th>镜头</th>
            <th>原片运镜 / 末尾转场</th>
            <th>素材状态</th>
            <th>运镜还原 / 节拍偏移</th>
            <th>锚点一致性</th>
            <th>质检建议 &amp; VLM 视觉评估</th>
          </tr>
        </thead>
        <tbody>
          ${p.shots.map((s) => {
            const status = s.generated_clip_path
              ? `<span class="badge badge-pass">已生成/回传</span>`
              : `<span class="badge badge-muted">未生成（暂用原片占位）</span>`;
            const offsetStr = s.qa.checked && typeof s.qa.timing_offset_ms === "number"
              ? `<br/><span class="hint">节拍偏移 ${s.qa.timing_offset_ms >= 0 ? "+" : ""}${s.qa.timing_offset_ms}ms</span>`
              : "";
            const camScore = s.qa.checked ? `<strong>${s.qa.camera_fidelity_score}</strong> / 100${offsetStr}` : "-";
            const ancScore = s.qa.checked ? `<strong>${s.qa.visual_anchor_score}</strong> / 100` : "-";
            let notes = s.qa.checked
              ? (s.qa.issues.length ? s.qa.issues.join("；") : "✅ 各项指标达标，可直接合成")
              : "等待生成或上传视频";
            if (s.qa.vlm_notes) {
              notes += `\n【AI视觉核查】${s.qa.vlm_notes}`;
            }
            return `
              <tr>
                <td><strong>${s.shot_id}</strong> (${s.duration_sec.toFixed(1)}s)</td>
                <td>${s.camera.motion_label_zh}<br/><span class="hint">转场：${s.transition_out ? s.transition_out.label_zh : "片尾"}</span></td>
                <td>${status}</td>
                <td>${camScore}</td>
                <td>${ancScore}</td>
                <td style="max-width:360px;font-size:12px;color:#cbd5e1;white-space:pre-line;">${escapeHtml(notes)}</td>
              </tr>
            `;
          }).join("")}
        </tbody>
      </table>
    `;
  }

  const finalWrap = document.getElementById("finalResultWrap");
  if (p.final_video_path) {
    finalWrap.classList.remove("hidden");
    const finalUrl = fileUrl(p.final_video_path);
    document.getElementById("finalVideoPlayer").src = finalUrl;
    document.getElementById("downloadFinalBtn").href = finalUrl;

    const sbsBox = document.getElementById("sbsBox");
    if (p.side_by_side_path) {
      sbsBox.classList.remove("hidden");
      const sbsUrl = fileUrl(p.side_by_side_path);
      document.getElementById("sbsVideoPlayer").src = sbsUrl;
      document.getElementById("downloadSbsBtn").href = sbsUrl;
    } else {
      sbsBox.classList.add("hidden");
    }
  } else {
    finalWrap.classList.add("hidden");
  }
}

function escapeHtml(str) {
  return String(str || "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;");
}

// ───────────────────── Event Listeners ─────────────────────

document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll(".step-tab").forEach((btn) => {
    btn.addEventListener("click", () => goToStep(Number(btn.dataset.step)));
  });

  document.getElementById("projectSelect").addEventListener("change", (e) => {
    loadProjectById(e.target.value);
  });

  document.getElementById("newProjectBtn").addEventListener("click", async () => {
    const name = prompt("请输入新复刻项目名称：", `穿搭带货复刻 #${allProjects.length + 1}`);
    if (!name) return;
    const fd = new FormData();
    fd.append("name", name);
    const created = await apiFetch("/api/projects", { method: "POST", body: fd });
    await refreshProjects(created.project_id);
    showToast(`已创建项目「${created.name}」`);
  });

  // Step 1 upload
  const dropzone = document.getElementById("sourceDropzone");
  const fileInput = document.getElementById("sourceVideoInput");
  const handleVideoUpload = async (file) => {
    if (!file) return;
    setLoading(true, "正在上传原视频并执行光流拆镜、运镜与转场识别...");
    try {
      const fd = new FormData();
      fd.append("file", file);
      currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/source-video`, {
        method: "POST",
        body: fd,
      });
      await refreshProjects(currentProject.project_id);
      showToast(`拆镜完成！共识别出 ${currentProject.shots.length} 个镜头`);
    } catch (e) {
      showToast("分析失败: " + e.message);
    } finally {
      setLoading(false);
    }
  };

  fileInput.addEventListener("change", (e) => handleVideoUpload(e.target.files[0]));
  dropzone.addEventListener("dragover", (e) => { e.preventDefault(); dropzone.classList.add("dragover"); });
  dropzone.addEventListener("dragleave", () => dropzone.classList.remove("dragover"));
  dropzone.addEventListener("drop", (e) => {
    e.preventDefault();
    dropzone.classList.remove("dragover");
    handleVideoUpload(e.dataTransfer.files[0]);
  });

  document.getElementById("cutSensitivity").addEventListener("input", (e) => {
    document.getElementById("sensValue").textContent = Number(e.target.value).toFixed(2);
  });
  document.getElementById("minShotSec").addEventListener("input", (e) => {
    document.getElementById("minShotValue").textContent = Number(e.target.value).toFixed(1);
  });

  document.getElementById("reanalyzeBtn").addEventListener("click", async () => {
    if (!currentProject.source_video_path) {
      showToast("请先上传原视频");
      return;
    }
    const rawCuts = document.getElementById("manualCutTimes").value.trim();
    const manualCuts = rawCuts
      ? rawCuts.split(/[,，\s]+/).map(Number).filter((n) => !Number.isNaN(n) && n > 0)
      : null;

    setLoading(true, "正在重新拆镜并分析运镜与转场...");
    try {
      currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/analyze`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          cut_sensitivity: Number(document.getElementById("cutSensitivity").value),
          min_shot_sec: Number(document.getElementById("minShotSec").value),
          manual_cut_times: manualCuts,
        }),
      });
      showToast(`重新拆镜完成：共 ${currentProject.shots.length} 个镜头`);
      renderAll();
    } catch (e) {
      showToast("重新分析失败: " + e.message);
    } finally {
      setLoading(false);
    }
  });

  // Step 2 asset uploads
  document.querySelectorAll(".asset-slot").forEach((slot) => {
    const input = slot.querySelector("input[type=file]");
    slot.addEventListener("click", () => input.click());
    input.addEventListener("change", async (e) => {
      const file = e.target.files[0];
      if (!file) return;
      setLoading(true, "正在上传替换素材...");
      try {
        const fd = new FormData();
        fd.append("asset_type", slot.dataset.asset);
        fd.append("file", file);
        currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/assets/upload`, {
          method: "POST",
          body: fd,
        });
        showToast("素材已上传，全镜头提示词已同步更新");
        renderAll();
      } catch (err) {
        showToast("素材上传失败: " + err.message);
      } finally {
        setLoading(false);
      }
    });
  });

  document.getElementById("saveAssetsBtn").addEventListener("click", async () => {
    currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/assets`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        category: document.getElementById("assetCategory").value,
        model_desc: document.getElementById("modelDesc").value,
        garment_desc: document.getElementById("garmentDesc").value,
        background_desc: document.getElementById("backgroundDesc").value,
      }),
    });
    showToast("已保存设定并刷新全部镜头的 Nano Banana / Google Flow 提示词！");
    renderAll();
  });

  // Step 3 export zip
  document.getElementById("exportPackBtn").addEventListener("click", async () => {
    if (!currentProject.shots.length) {
      showToast("请先完成第 1 步拆镜");
      return;
    }
    setLoading(true, "正在打包 Google Flow 任务包 (.zip)...");
    try {
      const res = await apiFetch(`/api/projects/${currentProject.project_id}/export-flow-pack`, {
        method: "POST",
      });
      await loadProjectById(currentProject.project_id);
      const a = document.createElement("a");
      a.href = res.download_url;
      a.download = `${currentProject.project_id}_google_flow_pack.zip`;
      a.click();
      showToast("Google Flow 任务包已导出！");
    } catch (e) {
      showToast("导出失败: " + e.message);
    } finally {
      setLoading(false);
    }
  });

  // Step 4 QA & Assemble
  document.getElementById("runQaBtn").addEventListener("click", async () => {
    setLoading(true, "正在对全部已回传镜头运行光流运镜质检...");
    try {
      currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/run-qa`, {
        method: "POST",
      });
      showToast("质检完成！");
      renderAll();
    } catch (e) {
      showToast("质检失败: " + e.message);
    } finally {
      setLoading(false);
    }
  });

  document.getElementById("assembleBtn").addEventListener("click", async () => {
    if (!currentProject.shots.length) {
      showToast("请先完成第 1 步拆镜");
      return;
    }
    setLoading(true, "正在进行毫秒级节拍对齐、物理转场合成与原音轨无损混流...");
    try {
      currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/assemble`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          audio_mode: document.getElementById("renderAudioMode").value,
          timing_mode: document.getElementById("renderTimingMode").value,
          lock_camera_trajectory: document.getElementById("renderLockCamera")?.checked ?? true,
          target_fps: Number(document.getElementById("renderFps").value),
          preserve_transitions: document.getElementById("renderPreserveTransitions").checked,
          add_side_by_side: document.getElementById("renderSideBySide").checked,
        }),
      });
      showToast("🎉 1:1 复刻成片合成完成！");
      renderAll();
    } catch (e) {
      showToast("合成失败: " + e.message);
    } finally {
      setLoading(false);
    }
  });

  // Gemini API Modal & Batch Automation
  const apiModal = document.getElementById("apiModal");
  window.openApiModal = () => {
    if (apiModal) {
      apiModal.classList.remove("hidden");
      const inp = document.getElementById("apiKeyInput");
      if (inp) setTimeout(() => inp.focus(), 50);
    }
  };
  window.closeApiModal = () => {
    if (apiModal) apiModal.classList.add("hidden");
  };
  document.getElementById("apiConfigBtn")?.addEventListener("click", window.openApiModal);
  document.getElementById("closeApiModalBtn")?.addEventListener("click", window.closeApiModal);
  const runGeminiProbe = async () => {
    const box = document.getElementById("apiProbeStatus");
    if (box) {
      box.classList.remove("hidden");
      box.textContent = "⏳ 正在检测 API Key 与免费/付费层额度...";
    }
    try {
      const info = await apiFetch("/api/gemini/probe");
      if (box) box.textContent = info.message || "检测完成";
      showToast(info.message || "检测完成");
      return info;
    } catch (e) {
      if (box) box.textContent = "检测失败: " + e.message;
      showToast("检测失败: " + e.message);
      return null;
    }
  };

  document.getElementById("probeApiBtn")?.addEventListener("click", runGeminiProbe);

  document.getElementById("saveApiConfigBtn")?.addEventListener("click", async () => {
    const key = document.getElementById("apiKeyInput").value.trim();
    if (!key) {
      showToast("请输入 Gemini API Key");
      return;
    }
    try {
      await apiFetch("/api/gemini/config", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          api_key: key,
          save_to_local_env: document.getElementById("saveApiEnvCheck").checked,
        }),
      });
      document.getElementById("apiKeyInput").value = "";
      await refreshGeminiStatus();
      const probe = await runGeminiProbe();
      if (probe && probe.tier_hint === "paid_full") {
        window.closeApiModal();
      }
    } catch (e) {
      showToast("保存失败: " + e.message);
    }
  });

  document.getElementById("apiVlmEnrichBtn")?.addEventListener("click", async () => {
    if (!geminiConfigured) {
      window.openApiModal();
      showToast("请先配置 Gemini API Key（免费层即可使用）");
      return;
    }
    setLoading(true, "正在用 Gemini 3.5 Flash 逐镜看图反推精确动作、景别与手势提示词...");
    try {
      const res = await apiFetch(`/api/projects/${currentProject.project_id}/api-vlm-enrich`, {
        method: "POST",
      });
      currentProject = res.project || res;
      showToast(`🧠 VLM 反推完成！已优化 ${res.enriched_shots ?? currentProject.shots.length} 个镜头的动作提示词`);
      renderAll();
    } catch (e) {
      showToast("VLM 视觉反推失败: " + e.message);
    } finally {
      setLoading(false);
    }
  });

  document.getElementById("apiEditAllFramesBtn").addEventListener("click", async () => {
    if (!geminiConfigured) {
      apiModal.classList.remove("hidden");
      showToast("请先配置 Gemini API Key");
      return;
    }
    const imageModel = document.getElementById("apiImageModel").value;
    setLoading(true, `正在调用 ${imageModel} 批量生成全部镜头的改后首帧...`);
    try {
      currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/api-edit-all-frames`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ frame_role: "start", image_model: imageModel, image_size: "2K" }),
      });
      showToast("✨ 全部镜头首帧锚点生成完成！");
      renderAll();
    } catch (e) {
      showToast("批量改帧失败: " + e.message);
    } finally {
      setLoading(false);
    }
  });

  document.getElementById("apiRunAllBtn").addEventListener("click", async () => {
    if (!geminiConfigured) {
      apiModal.classList.remove("hidden");
      showToast("请先配置 Gemini API Key");
      return;
    }
    const imageModel = document.getElementById("apiImageModel").value;
    const resolution = document.getElementById("apiVideoResolution").value;
    setLoading(true, `正在全自动执行第 2→3→4 步（${imageModel} + Omni 1.2 Flash ${resolution} + 转场合成），请耐心等待...`);
    try {
      currentProject = await apiFetch(`/api/projects/${currentProject.project_id}/api-run-all`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          image_model: imageModel,
          image_size: "2K",
          resolution,
          skip_existing_keyframes: true,
          skip_existing_videos: true,
          run_vlm_qa: true,
        }),
      });
      showToast("🎉 全自动复刻与成片合成完成！");
      renderAll();
      goToStep(4);
    } catch (e) {
      showToast("全自动运行中断: " + e.message);
    } finally {
      setLoading(false);
    }
  });

  const hualunModal = document.getElementById("hualunModal");
  window.openHualunModal = () => {
    if (hualunModal) {
      hualunModal.classList.remove("hidden");
      refreshHualunStatus(false);
    }
  };
  window.closeHualunModal = () => {
    if (hualunModal) hualunModal.classList.add("hidden");
  };
  document.getElementById("refreshHualunBtn")?.addEventListener("click", () => refreshHualunStatus(true));

  refreshHualunStatus(false);
  refreshGeminiStatus();
  refreshProjects();
});
