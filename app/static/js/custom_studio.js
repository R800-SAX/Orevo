(() => {
  const COLOR_MAP = {
    Black: { fill: '#19191B', stroke: '#45433E', shade: '#101012', ink: '#F7F4EE' },
    White: { fill: '#FAF8F4', stroke: '#CFC9BC', shade: '#E9E4D8', ink: '#111111' },
    Beige: { fill: '#DDD2BE', stroke: '#B6A88E', shade: '#C9BCA5', ink: '#111111' },
    Grey:  { fill: '#7A7C80', stroke: '#55575B', shade: '#636569', ink: '#F7F4EE' },
  };

  const OVERSIZED_PATH = 'M110,92 L162,74 C180,96 220,96 238,74 L290,92 L366,174 L322,222 L286,182 L286,426 L114,426 L114,182 L78,222 L34,174 Z';
  const REGULAR_PATH   = 'M128,88 L168,74 C184,92 216,92 232,74 L272,88 L334,154 L300,190 L274,160 L274,418 L126,418 L126,160 L100,190 L66,154 Z';

  const ARTWORK_STAMPS = {
    star: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"><polygon points="100,12 124,74 190,76 138,116 156,180 100,142 44,180 62,116 10,76 76,74" fill="none" stroke="currentColor" stroke-width="8" stroke-linejoin="round"/></svg>`,
    monolith: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"><rect x="20" y="20" width="160" height="160" fill="none" stroke="currentColor" stroke-width="8"/><line x1="20" y1="70" x2="180" y2="70" stroke="currentColor" stroke-width="6"/><rect x="55" y="100" width="90" height="50" fill="currentColor"/></svg>`,
    crosshair: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"><circle cx="100" cy="100" r="68" fill="none" stroke="currentColor" stroke-width="8"/><line x1="100" y1="10" x2="100" y2="190" stroke="currentColor" stroke-width="8"/><line x1="10" y1="100" x2="190" y2="100" stroke="currentColor" stroke-width="8"/></svg>`,
    globe: `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 200 200"><circle cx="100" cy="100" r="76" fill="none" stroke="currentColor" stroke-width="7"/><ellipse cx="100" cy="100" rx="38" ry="76" fill="none" stroke="currentColor" stroke-width="6"/><line x1="24" y1="100" x2="176" y2="100" stroke="currentColor" stroke-width="6"/><line x1="36" y1="62" x2="164" y2="62" stroke="currentColor" stroke-width="5"/><line x1="36" y1="138" x2="164" y2="138" stroke="currentColor" stroke-width="5"/></svg>`,
  };

  let state = {
    mode: 'design_studio', // 'design_studio' | 'upload_design'
    type: 'Oversized',
    color: 'Black',
    size: 'M',
    quantity: 2,
    activeSide: 'front', // 'front' | 'back'
    printZoneBg: { front: 'transparent', back: 'transparent' },
    canvasJson: { front: null, back: null },
    history: { front: [], back: [] },
    redoStack: { front: [], back: [] },
    uploadSide: {
      front: { file: null, dataUrl: null, scale: 80, x: 0, y: 0 },
      back: { file: null, dataUrl: null, scale: 80, x: 0, y: 0 },
    },
    refFiles: [],
    isLoadingSide: false,
  };

  let fabricCanvas = null;

  function initFabric() {
    const el = document.getElementById('designCanvas');
    if (!el || typeof fabric === 'undefined') return;
    fabricCanvas = new fabric.Canvas('designCanvas', {
      preserveObjectStacking: true,
      selection: true,
    });
    fabricCanvas.on('object:added', recordHistory);
    fabricCanvas.on('object:modified', recordHistory);
    fabricCanvas.on('object:removed', recordHistory);
    fabricCanvas.on('selection:created', syncInspectorFromSelection);
    fabricCanvas.on('selection:updated', syncInspectorFromSelection);
    saveSideState('front');
  }

  function recordHistory() {
    if (state.isLoadingSide || !fabricCanvas) return;
    const snap = JSON.stringify(fabricCanvas.toJSON());
    const stack = state.history[state.activeSide];
    if (stack[stack.length - 1] !== snap) {
      stack.push(snap);
      if (stack.length > 30) stack.shift();
      state.redoStack[state.activeSide] = [];
    }
    state.canvasJson[state.activeSide] = snap;
  }

  function saveSideState(side) {
    if (!fabricCanvas) return;
    state.canvasJson[side] = JSON.stringify(fabricCanvas.toJSON());
  }

  function loadSideState(side) {
    if (!fabricCanvas) return;
    state.isLoadingSide = true;
    const json = state.canvasJson[side];
    fabricCanvas.clear();
    fabricCanvas.setBackgroundColor(state.printZoneBg[side] || 'transparent', () => {
      if (json) {
        fabricCanvas.loadFromJSON(json, () => {
          fabricCanvas.renderAll();
          state.isLoadingSide = false;
        });
      } else {
        fabricCanvas.renderAll();
        state.isLoadingSide = false;
      }
    });
  }

  function switchSide(side) {
    if (state.activeSide === side) return;
    saveSideState(state.activeSide);
    state.activeSide = side;
    document.getElementById('tabSideFront').className = side === 'front' ? 'btn btn-orevo flex-fill' : 'btn btn-orevo-outline flex-fill';
    document.getElementById('tabSideBack').className = side === 'back' ? 'btn btn-orevo flex-fill' : 'btn btn-orevo-outline flex-fill';
    loadSideState(side);
    renderTeeMockup();
    renderUploadOverlayPreview();
  }

  function setMode(mode) {
    state.mode = mode;
    document.getElementById('optCardDesign').classList.toggle('border-dark', mode === 'design_studio');
    document.getElementById('optCardDesign').classList.toggle('bg-dark', mode === 'design_studio');
    document.getElementById('optCardDesign').classList.toggle('text-white', mode === 'design_studio');
    document.getElementById('optCardUpload').classList.toggle('border-dark', mode === 'upload_design');
    document.getElementById('optCardUpload').classList.toggle('bg-dark', mode === 'upload_design');
    document.getElementById('optCardUpload').classList.toggle('text-white', mode === 'upload_design');

    document.getElementById('designToolbarPanel').classList.toggle('d-none', mode !== 'design_studio');
    document.getElementById('uploadStudioPanel').classList.toggle('d-none', mode !== 'upload_design');
    document.getElementById('fabricCanvasWrap').classList.toggle('d-none', mode !== 'design_studio');
    document.getElementById('uploadOverlayWrap').classList.toggle('d-none', mode !== 'upload_design');
    renderUploadOverlayPreview();
  }

  function renderTeeMockup() {
    const c = COLOR_MAP[state.color] || COLOR_MAP.Black;
    const body = document.getElementById('studioTeeBody');
    const collar = document.getElementById('studioTeeCollar');
    const seam = document.getElementById('studioTeeSeam');
    body.setAttribute('d', state.type === 'Oversized' ? OVERSIZED_PATH : REGULAR_PATH);
    body.setAttribute('fill', c.fill);
    body.setAttribute('stroke', c.stroke);
    collar.setAttribute('stroke', c.stroke);
    seam.setAttribute('stroke', c.shade);
    collar.setAttribute(
      'd',
      state.activeSide === 'front'
        ? 'M162,74 C180,104 220,104 238,74'
        : 'M162,74 C180,82 220,82 238,74'
    );
    document.getElementById('studioLiveReadout').textContent =
      `${state.type.toUpperCase()} · ${state.color.toUpperCase()} · SIZE ${state.size} · ${state.activeSide.toUpperCase()} VIEW`;
  }

  function renderUploadOverlayPreview() {
    const u = state.uploadSide[state.activeSide];
    const img = document.getElementById('uploadOverlayImg');
    const empty = document.getElementById('uploadOverlayEmpty');
    if (u.dataUrl) {
      img.src = u.dataUrl;
      img.classList.remove('d-none');
      empty.classList.add('d-none');
      img.style.transform = `translate(${u.x}px, ${u.y}px) scale(${u.scale / 100})`;
    } else {
      img.classList.add('d-none');
      empty.classList.remove('d-none');
    }
  }

  // ---- TOOLBAR ACTIONS ----
  function addText() {
    if (!fabricCanvas) return;
    const c = COLOR_MAP[state.color] || COLOR_MAP.Black;
    const txt = new fabric.IText('OREVO', {
      left: 110,
      top: 120,
      fontFamily: document.getElementById('toolFontFamily').value,
      fontSize: Number(document.getElementById('toolFontSize').value || 28),
      fill: document.getElementById('toolTextColor').value || c.ink,
      fontWeight: '700',
    });
    fabricCanvas.add(txt);
    fabricCanvas.setActiveObject(txt);
    fabricCanvas.renderAll();
  }

  function addImageToCanvas(file) {
    if (!fabricCanvas || !file) return;
    const reader = new FileReader();
    reader.onload = (ev) => {
      fabric.Image.fromURL(ev.target.result, (img) => {
        const scale = Math.min(160 / img.width, 160 / img.height, 1);
        img.set({ left: 45, top: 60, scaleX: scale, scaleY: scale });
        fabricCanvas.add(img);
        fabricCanvas.setActiveObject(img);
        fabricCanvas.renderAll();
      });
    };
    reader.readAsDataURL(file);
  }

  function addArtworkStamp(key) {
    if (!fabricCanvas) return;
    const c = COLOR_MAP[state.color] || COLOR_MAP.Black;
    const rawSvg = ARTWORK_STAMPS[key].replace(/currentColor/g, c.ink);
    fabric.loadSVGFromString(rawSvg, (objects, options) => {
      const grp = fabric.util.groupSVGElements(objects, options);
      grp.set({ left: 65, top: 75, scaleX: 0.55, scaleY: 0.55 });
      fabricCanvas.add(grp);
      fabricCanvas.setActiveObject(grp);
      fabricCanvas.renderAll();
    });
  }

  function syncInspectorFromSelection() {
    const obj = fabricCanvas ? fabricCanvas.getActiveObject() : null;
    if (!obj) return;
    if (obj.type === 'i-text' || obj.type === 'text') {
      document.getElementById('toolFontFamily').value = obj.fontFamily || 'Space Grotesk';
      document.getElementById('toolFontSize').value = obj.fontSize || 28;
      if (typeof obj.fill === 'string' && obj.fill.startsWith('#')) {
        document.getElementById('toolTextColor').value = obj.fill;
      }
    }
    document.getElementById('toolRotate').value = Math.round(obj.angle || 0);
    document.getElementById('toolScale').value = Math.round((obj.scaleX || 1) * 100);
  }

  function undo() {
    const stack = state.history[state.activeSide];
    if (stack.length <= 1) return;
    const current = stack.pop();
    state.redoStack[state.activeSide].push(current);
    const prev = stack[stack.length - 1];
    state.canvasJson[state.activeSide] = prev;
    loadSideState(state.activeSide);
  }

  function redo() {
    const rStack = state.redoStack[state.activeSide];
    if (!rStack.length) return;
    const next = rStack.pop();
    state.history[state.activeSide].push(next);
    state.canvasJson[state.activeSide] = next;
    loadSideState(state.activeSide);
  }

  function deleteSelected() {
    if (!fabricCanvas) return;
    const active = fabricCanvas.getActiveObjects();
    active.forEach(o => fabricCanvas.remove(o));
    fabricCanvas.discardActiveObject();
    fabricCanvas.renderAll();
  }

  function resetCurrentSide() {
    if (!fabricCanvas) return;
    state.printZoneBg[state.activeSide] = 'transparent';
    fabricCanvas.clear();
    fabricCanvas.setBackgroundColor('transparent', () => {
      fabricCanvas.renderAll();
      saveSideState(state.activeSide);
      recordHistory();
    });
  }

  // ---- COMPOSITE PREVIEW GENERATOR (FOR MYSQL PERSISTENCE & ADMIN VIEW) ----
  async function generateCompositePreview(side) {
    const W = 500, H = 600;
    const off = document.createElement('canvas');
    off.width = W;
    off.height = H;
    const ctx = off.getContext('2d');

    ctx.fillStyle = '#EFECE4';
    ctx.fillRect(0, 0, W, H);

    const c = COLOR_MAP[state.color] || COLOR_MAP.Black;
    const pathStr = state.type === 'Oversized' ? OVERSIZED_PATH : REGULAR_PATH;
    ctx.save();
    ctx.scale(W / 400, H / 480);
    const p2d = new Path2D(pathStr);
    ctx.fillStyle = c.fill;
    ctx.fill(p2d);
    ctx.lineWidth = 2;
    ctx.strokeStyle = c.stroke;
    ctx.stroke(p2d);
    ctx.restore();

    if (state.mode === 'design_studio' && fabricCanvas) {
      let dataUrl = null;
      if (side === state.activeSide) {
        fabricCanvas.discardActiveObject();
        fabricCanvas.renderAll();
        dataUrl = fabricCanvas.toDataURL({ format: 'png', multiplier: 2 });
      } else if (state.canvasJson[side]) {
        const tmpEl = document.createElement('canvas');
        tmpEl.width = 220;
        tmpEl.height = 260;
        const tmpFab = new fabric.StaticCanvas(tmpEl);
        await new Promise((resolve) => {
          tmpFab.setBackgroundColor(state.printZoneBg[side] || 'transparent', () => {
            tmpFab.loadFromJSON(state.canvasJson[side], () => {
              tmpFab.renderAll();
              dataUrl = tmpFab.toDataURL({ format: 'png', multiplier: 2 });
              resolve();
            });
          });
        });
      }
      if (dataUrl) {
        await new Promise((resolve) => {
          const im = new Image();
          im.onload = () => {
            ctx.drawImage(im, 145, 165, 210, 250);
            resolve();
          };
          im.src = dataUrl;
        });
      }
    } else if (state.mode === 'upload_design' && state.uploadSide[side].dataUrl) {
      const u = state.uploadSide[side];
      await new Promise((resolve) => {
        const im = new Image();
        im.onload = () => {
          const boxW = 210 * (u.scale / 100);
          const ratio = im.height / im.width;
          const drawH = Math.min(240, boxW * ratio);
          const drawW = drawH / ratio;
          const dx = 145 + (210 - drawW) / 2 + u.x;
          const dy = 175 + (240 - drawH) / 2 + u.y;
          ctx.drawImage(im, dx, dy, drawW, drawH);
          resolve();
        };
        im.onerror = resolve;
        im.src = u.dataUrl;
      });
    }

    return off.toDataURL('image/png');
  }

  // ---- UPLOAD ZONE WIRING (MODE B) ----
  function handleSideFile(side, file) {
    if (!file) return;
    const ext = file.name.split('.').pop().toLowerCase();
    if (!['png', 'jpg', 'jpeg', 'svg'].includes(ext)) {
      OREVO.toast('Supported artwork formats: PNG, JPG, JPEG, SVG.', true);
      return;
    }
    if (file.size > 10 * 1024 * 1024) {
      OREVO.toast('File must be under 10 MB.', true);
      return;
    }
    const reader = new FileReader();
    reader.onload = (ev) => {
      state.uploadSide[side].file = file;
      state.uploadSide[side].dataUrl = ev.target.result;
      document.getElementById(`previewBox_${side}`).classList.remove('d-none');
      document.getElementById(`previewThumb_${side}`).src = ev.target.result;
      document.getElementById(`previewName_${side}`).textContent = file.name;
      if (side !== state.activeSide) switchSide(side);
      else renderUploadOverlayPreview();
    };
    reader.readAsDataURL(file);
  }

  function clearSideUpload(side) {
    state.uploadSide[side].file = null;
    state.uploadSide[side].dataUrl = null;
    document.getElementById(`previewBox_${side}`).classList.add('d-none');
    document.getElementById(`fileInput_${side}`).value = '';
    renderUploadOverlayPreview();
  }

  document.addEventListener('DOMContentLoaded', () => {
    initFabric();
    renderTeeMockup();

    // Tee Type pills
    document.querySelectorAll('.js-studio-type').forEach(btn => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('.js-studio-type').forEach(b => { b.className = 'btn btn-orevo-outline btn-sm js-studio-type'; });
        btn.className = 'btn btn-orevo btn-sm js-studio-type';
        state.type = btn.dataset.val;
        document.getElementById('inputTeeType').value = state.type;
        renderTeeMockup();
      });
    });

    // Color swatches
    document.querySelectorAll('.js-studio-color').forEach(btn => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('.js-studio-color').forEach(b => b.classList.remove('ring-active'));
        btn.classList.add('ring-active');
        state.color = btn.dataset.val;
        document.getElementById('inputTeeColor').value = state.color;
        document.getElementById('selectedColorName').textContent = state.color;
        renderTeeMockup();
      });
    });

    // Size pills
    document.querySelectorAll('.js-studio-size').forEach(btn => {
      btn.addEventListener('click', () => {
        document.querySelectorAll('.js-studio-size').forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        state.size = btn.dataset.val;
        document.getElementById('inputTeeSize').value = state.size;
        renderTeeMockup();
      });
    });

    // Toolbar controls
    document.getElementById('btnAddText').addEventListener('click', addText);
    document.getElementById('btnUploadCanvasImg').addEventListener('click', () => document.getElementById('canvasImgInput').click());
    document.getElementById('canvasImgInput').addEventListener('change', (e) => addImageToCanvas(e.target.files[0]));
    document.getElementById('btnUndo').addEventListener('click', undo);
    document.getElementById('btnRedo').addEventListener('click', redo);
    document.getElementById('btnDeleteEl').addEventListener('click', deleteSelected);
    document.getElementById('btnResetDesign').addEventListener('click', resetCurrentSide);

    document.getElementById('toolFontFamily').addEventListener('change', (e) => {
      const obj = fabricCanvas && fabricCanvas.getActiveObject();
      if (obj && (obj.type === 'i-text' || obj.type === 'text')) {
        obj.set('fontFamily', e.target.value);
        fabricCanvas.renderAll();
        recordHistory();
      }
    });
    document.getElementById('toolFontSize').addEventListener('input', (e) => {
      const obj = fabricCanvas && fabricCanvas.getActiveObject();
      if (obj && (obj.type === 'i-text' || obj.type === 'text')) {
        obj.set('fontSize', Number(e.target.value));
        fabricCanvas.renderAll();
        recordHistory();
      }
    });
    document.getElementById('toolTextColor').addEventListener('input', (e) => {
      const obj = fabricCanvas && fabricCanvas.getActiveObject();
      if (obj && (obj.type === 'i-text' || obj.type === 'text')) {
        obj.set('fill', e.target.value);
        fabricCanvas.renderAll();
        recordHistory();
      }
    });
    document.getElementById('toolRotate').addEventListener('input', (e) => {
      const obj = fabricCanvas && fabricCanvas.getActiveObject();
      if (obj) {
        obj.set('angle', Number(e.target.value));
        fabricCanvas.renderAll();
        recordHistory();
      }
    });
    document.getElementById('toolScale').addEventListener('input', (e) => {
      const obj = fabricCanvas && fabricCanvas.getActiveObject();
      if (obj) {
        const sc = Number(e.target.value) / 100;
        obj.set({ scaleX: sc, scaleY: sc });
        fabricCanvas.renderAll();
        recordHistory();
      }
    });
    document.getElementById('toolZoneBg').addEventListener('change', (e) => {
      if (!fabricCanvas) return;
      state.printZoneBg[state.activeSide] = e.target.value;
      fabricCanvas.setBackgroundColor(e.target.value, () => fabricCanvas.renderAll());
    });

    document.querySelectorAll('.js-stamp-btn').forEach(b => {
      b.addEventListener('click', () => addArtworkStamp(b.dataset.stamp));
    });

    // Mode B drag-and-drop zones
    ['front', 'back'].forEach(side => {
      const zone = document.getElementById(`dropZone_${side}`);
      const inp = document.getElementById(`fileInput_${side}`);
      zone.addEventListener('dragover', (e) => { e.preventDefault(); zone.classList.add('border-dark'); });
      zone.addEventListener('dragleave', () => zone.classList.remove('border-dark'));
      zone.addEventListener('drop', (e) => {
        e.preventDefault();
        zone.classList.remove('border-dark');
        if (e.dataTransfer.files.length) handleSideFile(side, e.dataTransfer.files[0]);
      });
      inp.addEventListener('change', (e) => {
        if (e.target.files.length) handleSideFile(side, e.target.files[0]);
      });
    });

    ['uploadScale', 'uploadPosX', 'uploadPosY'].forEach(id => {
      document.getElementById(id).addEventListener('input', () => {
        const u = state.uploadSide[state.activeSide];
        u.scale = Number(document.getElementById('uploadScale').value);
        u.x = Number(document.getElementById('uploadPosX').value);
        u.y = Number(document.getElementById('uploadPosY').value);
        renderUploadOverlayPreview();
      });
    });

    document.getElementById('refFilesInput').addEventListener('change', (e) => {
      state.refFiles = Array.from(e.target.files || []);
      document.getElementById('refFilesCount').textContent = state.refFiles.length ? `${state.refFiles.length} reference file(s) attached` : '';
    });

    // Submit form
    document.getElementById('customStudioForm').addEventListener('submit', async (e) => {
      e.preventDefault();
      const f = e.target;
      const qty = Number(f.quantity.value || 0);
      const alertBox = document.getElementById('customOrderAlert');
      alertBox.classList.add('d-none');

      if (qty < 2) {
        alertBox.textContent = 'Minimum order quantity for custom T-shirts is 2 pieces.';
        alertBox.className = 'alert alert-danger rounded-0 mb-3';
        OREVO.toast('Minimum order quantity is 2 pieces.', true);
        return;
      }

      const btn = document.getElementById('submitCustomBtn');
      btn.disabled = true;
      btn.textContent = 'GENERATING PREVIEWS & SUBMITTING...';

      try {
        saveSideState(state.activeSide);
        const [frontPng, backPng] = await Promise.all([
          generateCompositePreview('front'),
          generateCompositePreview('back'),
        ]);

        const fd = new FormData(f);
        fd.set('mode', state.mode);
        fd.set('tshirt_type', state.type);
        fd.set('tshirt_color', state.color);
        fd.set('size', state.size);
        fd.set('front_preview_data', frontPng);
        fd.set('back_preview_data', backPng);

        const placement = (state.uploadSide.front.file && state.uploadSide.back.file)
          ? 'Front + Back'
          : (state.uploadSide.back.file ? 'Back' : (state.uploadSide.front.file ? 'Front' : 'Front + Back'));
        if (!fd.get('print_placement')) fd.set('print_placement', placement);

        if (state.uploadSide.front.file) fd.set('front_design_file', state.uploadSide.front.file);
        if (state.uploadSide.back.file) fd.set('back_design_file', state.uploadSide.back.file);
        state.refFiles.forEach(rf => fd.append('reference_files', rf));

        fd.set('design_config_json', JSON.stringify({
          mode: state.mode,
          tshirt_type: state.type,
          tshirt_color: state.color,
          size: state.size,
          quantity: qty,
          print_zone_bg: state.printZoneBg,
          canvas_front: state.canvasJson.front ? JSON.parse(state.canvasJson.front) : null,
          canvas_back: state.canvasJson.back ? JSON.parse(state.canvasJson.back) : null,
          upload_transforms: {
            front: { scale: state.uploadSide.front.scale, x: state.uploadSide.front.x, y: state.uploadSide.front.y },
            back: { scale: state.uploadSide.back.scale, x: state.uploadSide.back.x, y: state.uploadSide.back.y },
          },
        }));

        const res = await OREVO.api('/api/custom-orders', { method: 'POST', body: fd });
        OREVO.toast(`Submitted! Reference ID: ${res.reference_number}`);
        window.location.href = res.confirmation_url || `/custom-order-confirmation/${res.reference_number}`;
      } catch (err) {
        alertBox.textContent = err.message;
        alertBox.className = 'alert alert-danger rounded-0 mb-3';
        OREVO.toast(err.message, true);
        btn.disabled = false;
        btn.textContent = 'SUBMIT CUSTOM ORDER';
      }
    });
  });

  window.OREVO_STUDIO = { setMode, switchSide, clearSideUpload };
})();
