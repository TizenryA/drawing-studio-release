import React, { useMemo, useState, useEffect } from 'react';
import { Check, ChevronDown, SlidersHorizontal, ExternalLink, Sparkles, Cpu } from 'lucide-react';
import { Field, taskStage } from '../ui';
import HelpTip from './HelpTip';
import {
  SEEDVR2_DIT_MODELS,
  SEEDVR2_COLOR_OPTIONS,
  SEEDVR2_ATTENTION_OPTIONS,
  SEEDVR2_OFFLOAD_OPTIONS,
  SEEDVR2_TILE_SIZE_OPTIONS,
  SEEDVR2_TILE_OVERLAP_OPTIONS,
  SEEDVR2_IMAGE_RESOLUTION_PRESETS,
  SEEDVR2_VIDEO_RESOLUTION_PRESETS,
  SEEDVR2_MAX_RESOLUTION_OPTIONS,
  SEEDVR2_VIDEO_BATCH_OPTIONS,
  SEEDVR2_PRESETS,
  SEEDVR2_FIELD_DOCS,
  isHighVramRuntime,
  getSeedVR2Preset,
  normalizeSeedVR2Config,
  detectSeedVR2Preset,
  summarizeSeedVR2Config,
  snapEven,
  snapFrameBatchSize,
} from '../seedvr2Config';
import { videoCrfOptions } from '../h3Video';

function LabelWithHelp({ text, docKey }) {
  return (
    <span className="label-with-help">
      <span>{text}</span>
      <HelpTip doc={SEEDVR2_FIELD_DOCS[docKey]} label={text} />
    </span>
  );
}

export default function SeedVR2Panel({
  value,
  onChange,
  mode = 'image',
  models = [],
  runtime = null,
  showCrf = false,
  defaultDetailsOpen = false,
}) {
  const isVideo = mode === 'video';
  const cfg = useMemo(() => normalizeSeedVR2Config(value, mode), [value, mode]);
  const activePreset = useMemo(() => detectSeedVR2Preset(cfg, mode), [cfg, mode]);
  const highVram = isHighVramRuntime(runtime);
  const [detailsOpen, setDetailsOpen] = useState(defaultDetailsOpen);
  const [resDraft, setResDraft] = useState(String(cfg.resolution));
  const [maxResDraft, setMaxResDraft] = useState(String(cfg.max_resolution));
  useEffect(() => { setResDraft(String(cfg.resolution)); }, [cfg.resolution]);
  useEffect(() => { setMaxResDraft(String(cfg.max_resolution)); }, [cfg.max_resolution]);
  const [openGroups, setOpenGroups] = useState({
    model: true,
    detail: true,
    memory: false,
    video: true,
  });

  const toggleGroup = key => setOpenGroups(old => ({ ...old, [key]: !old[key] }));

  const patch = updates => {
    const merged = { ...cfg, ...updates };
    // Auto-coordinate BlockSwap & offload_device so ComfyUI never errors
    if (('blocks_to_swap' in updates || 'swap_io_components' in updates) && (merged.blocks_to_swap > 0 || merged.swap_io_components)) {
      if (merged.offload_device === 'none') merged.offload_device = 'cpu';
    }
    if (updates.offload_device === 'none' && (merged.blocks_to_swap > 0 || merged.swap_io_components)) {
      merged.blocks_to_swap = 0;
      merged.swap_io_components = false;
    }
    if (isVideo && 'frame_batch_size' in updates) {
      const fbs = snapFrameBatchSize(merged.frame_batch_size, cfg.frame_batch_size);
      merged.frame_batch_size = fbs;
      if (merged.temporal_overlap >= fbs) {
        merged.temporal_overlap = Math.max(0, fbs - 1);
      }
    }
    if ('encode_tile_size' in updates && merged.encode_tile_overlap >= merged.encode_tile_size) {
      merged.encode_tile_overlap = Math.max(0, merged.encode_tile_size - 64);
    }
    if ('decode_tile_size' in updates && merged.decode_tile_overlap >= merged.decode_tile_size) {
      merged.decode_tile_overlap = Math.max(0, merged.decode_tile_size - 64);
    }
    const nextPreset = detectSeedVR2Preset(merged, mode);
    onChange({ ...merged, seedvr2_preset: nextPreset });
  };

  const applyPreset = presetId => {
    const presetCfg = getSeedVR2Preset(presetId, mode);
    onChange(presetCfg);
  };

  // Combine official recommended DiT models + any extra user-scanned SeedVR2 DiT models from Drive
  const ditOptions = useMemo(() => {
    const byFilename = new Map();
    const scannedByFile = new Map();
    for (const m of models || []) {
      const kind = String(m.kind || '').toLowerCase();
      if (kind !== 'seedvr2') continue;
      const fname = m.filename || m.comfy_name || m.name;
      if (!fname) continue;
      scannedByFile.set(fname, m);
    }
    for (const item of SEEDVR2_DIT_MODELS) {
      const found = scannedByFile.get(item.filename);
      const stage = found ? taskStage(found) : null;
      byFilename.set(item.filename, {
        ...item,
        found,
        stage,
        statusTag: stage === 'ready' ? 'GPU 已就绪' : found ? 'Drive 已存' : '需下载至 Drive',
      });
    }
    for (const [fname, m] of scannedByFile.entries()) {
      if (byFilename.has(fname) || /vae/i.test(fname)) continue;
      const stage = taskStage(m);
      byFilename.set(fname, {
        filename: fname,
        label: m.name || fname,
        shortLabel: m.name || fname,
        approxGb: m.size ? Number((m.size / 1073741824).toFixed(1)) : null,
        vramHint: 'Drive 自定义权重',
        repo: '',
        url: '',
        notes: m.notes || '来自 Drive seedvr2 目录的自定义模型',
        found: m,
        stage,
        statusTag: stage === 'ready' ? 'GPU 已就绪' : 'Drive 已存',
      });
    }
    if (cfg.dit_model && !byFilename.has(cfg.dit_model)) {
      byFilename.set(cfg.dit_model, {
        filename: cfg.dit_model,
        label: cfg.dit_model,
        shortLabel: cfg.dit_model,
        approxGb: null,
        vramHint: '自定义',
        repo: '',
        url: '',
        notes: '自定义模型文件名',
        found: null,
        stage: null,
        statusTag: '未在索引中',
      });
    }
    return Array.from(byFilename.values());
  }, [models, cfg.dit_model]);

  const selectedModelMeta = ditOptions.find(o => o.filename === cfg.dit_model) || ditOptions[0];
  const resPresets = isVideo ? SEEDVR2_VIDEO_RESOLUTION_PRESETS : SEEDVR2_IMAGE_RESOLUTION_PRESETS;
  const maxResKnown = SEEDVR2_MAX_RESOLUTION_OPTIONS.some(([v]) => v === cfg.max_resolution);
  const gpuLabel = runtime?.actual_gpu || runtime?.gpu || '';

  return (
    <div className="seedvr2-panel stack" style={{ gap: '12px' }}>
      {/* Top GPU & current spec bar */}
      <div className="seedvr2-summary-bar">
        <div className="row wrap" style={{ gap: '6px' }}>
          <span className="pill tone-info">
            <Sparkles size={11} />
            {activePreset === 'custom' ? '自定义微调' : `${SEEDVR2_PRESETS.find(p => p.id === activePreset)?.icon || ''} ${SEEDVR2_PRESETS.find(p => p.id === activePreset)?.name || ''}`}
          </span>
          {gpuLabel && (
            <span className={`pill ${highVram ? 'tone-ok' : 'tone-warn'}`}>
              <Cpu size={11} />
              {gpuLabel} · 推荐{highVram ? '满血高清' : '均衡/低显存'}
            </span>
          )}
        </div>
        <small className="muted" style={{ display: 'block', marginTop: '4px' }}>
          当前配置：{summarizeSeedVR2Config(cfg, mode)}
        </small>
      </div>

      {/* One-click recommended preset cards */}
      <div className="stack" style={{ gap: '8px' }}>
        <div className="row between wrap" style={{ gap: '6px' }}>
          <strong style={{ fontSize: '13px' }}>一键推荐设置</strong>
          <small className="muted">点击立即填入全套参数，下方仍可逐项微调</small>
        </div>
        <div className="seedvr2-preset-grid" role="group" aria-label="SeedVR2 一键推荐预设">
          {SEEDVR2_PRESETS.map(preset => {
            const branch = isVideo ? preset.video : preset.image;
            const selected = activePreset === preset.id;
            return (
              <button
                key={preset.id}
                type="button"
                className={`seedvr2-preset-card ${selected ? 'selected' : ''} preset-${preset.id}`}
                aria-pressed={selected}
                onClick={() => applyPreset(preset.id)}
              >
                <div className="row between" style={{ gap: '6px', width: '100%' }}>
                  <strong className="seedvr2-preset-title">
                    <span>{preset.icon}</span>
                    <span>{preset.name}</span>
                  </strong>
                  {selected && (
                    <span className="pill tone-ok">
                      <Check size={11} />
                      已选
                    </span>
                  )}
                </div>
                <small className="seedvr2-preset-sub">{preset.subtitle}</small>
                <small className="muted seedvr2-preset-desc">{preset.sceneHint}</small>
                <div className="row wrap" style={{ gap: '4px', marginTop: '4px' }}>
                  <span className="pill tone-muted">{preset.vramBadge}</span>
                  <span className="pill tone-muted">短边 {branch.resolution}{isVideo ? 'p' : 'px'}</span>
                  <span className="pill tone-muted">{branch.color_correction}</span>
                  {isVideo && <span className="pill tone-muted">Batch {branch.frame_batch_size} / 重叠 {branch.temporal_overlap}</span>}
                  {!isVideo && branch.input_noise_scale > 0 && <span className="pill tone-muted">噪声 {branch.input_noise_scale}</span>}
                </div>
              </button>
            );
          })}
        </div>
      </div>

      {/* Model readiness & official download guide when weight is missing from Drive */}
      {selectedModelMeta && !selectedModelMeta.found && selectedModelMeta.url && (
        <div className="seedvr2-model-hint" role="status">
          <div className="row between wrap" style={{ gap: '6px' }}>
            <span>
              <strong>模型提示：</strong>
              <code>{selectedModelMeta.filename}</code> 尚未在 Drive 索引中检测到（约 {selectedModelMeta.approxGb} GB）。
            </span>
            <a
              href={selectedModelMeta.url}
              target="_blank"
              rel="noreferrer"
              className="seedvr2-hf-link"
            >
              HuggingFace ({selectedModelMeta.repo})
              <ExternalLink size={12} />
            </a>
          </div>
          <small className="muted">
            请将权重放入 Google Drive 的 <code>DrawingStudio/models/seedvr2/</code> 后在「模型」页点「扫描新模型」（或由 ComfyUI 节点首次运行自动拉取）。
          </small>
        </div>
      )}

      {/* Collapsible Detailed Tuning Panel */}
      <div className="seedvr2-details-box">
        <button
          type="button"
          className="seedvr2-details-toggle"
          aria-expanded={detailsOpen}
          onClick={() => setDetailsOpen(v => !v)}
        >
          <span className="row" style={{ gap: '7px' }}>
            <SlidersHorizontal size={15} />
            <strong>详细调节选项</strong>
            <span className="muted small">模型 · 分辨率 · 色彩噪声 · 显存分块{isVideo ? ' · 视频时序' : ''}</span>
          </span>
          <ChevronDown size={16} className={detailsOpen ? 'rot-180' : ''} />
        </button>

        {detailsOpen && (
          <div className="seedvr2-details-body stack" style={{ gap: '10px' }}>
            {/* Group 1: Model & Resolution */}
            <div className="seedvr2-group">
              <button type="button" className="seedvr2-group-head" aria-expanded={openGroups.model} onClick={() => toggleGroup('model')}>
                <span>① 模型与分辨率</span>
                <ChevronDown size={15} className={openGroups.model ? 'rot-180' : ''} />
              </button>
              {openGroups.model && (
                <div className="seedvr2-group-body stack" style={{ gap: '10px' }}>
                  <Field
                    label={<LabelWithHelp text="DiT 精修模型" docKey="dit_model" />}
                    hint={selectedModelMeta ? `${selectedModelMeta.statusTag}${selectedModelMeta.approxGb ? ` · 约 ${selectedModelMeta.approxGb} GB` : ''} · ${selectedModelMeta.notes}` : undefined}
                  >
                    <select
                      aria-label="SeedVR2 DiT 精修模型"
                      value={cfg.dit_model}
                      onChange={e => patch({ dit_model: e.target.value })}
                    >
                      {ditOptions.map(opt => (
                        <option key={opt.filename} value={opt.filename}>
                          {opt.label}（{opt.statusTag}{opt.approxGb ? ` · ${opt.approxGb}G` : ''}）
                        </option>
                      ))}
                    </select>
                  </Field>

                  <Field label={<LabelWithHelp text="目标短边分辨率（px，偶数）" docKey="resolution" />}>
                    <div className="stack" style={{ gap: '6px' }}>
                      <div className="chips compact" style={{ margin: 0 }}>
                        {resPresets.map(r => (
                          <button
                            key={r}
                            type="button"
                            className={cfg.resolution === r ? 'selected' : ''}
                            onClick={() => patch({ resolution: r })}
                          >
                            {r}{isVideo ? 'p' : ''}
                          </button>
                        ))}
                      </div>
                      <input
                        aria-label="自定义目标短边分辨率"
                        type="number"
                        min={128}
                        max={isVideo ? 4096 : 8192}
                        step={2}
                        value={resDraft}
                        onChange={e => setResDraft(e.target.value)}
                        onBlur={e => {
                          const snapped = snapEven(e.target.value, 128, isVideo ? 4096 : 8192, cfg.resolution);
                          setResDraft(String(snapped));
                          patch({ resolution: snapped });
                        }}
                      />
                    </div>
                  </Field>

                  <Field label={<LabelWithHelp text="最长边上限（max_resolution）" docKey="max_resolution" />}>
                    <div className="grid-two">
                      <select
                        aria-label="最长边上限预设"
                        value={maxResKnown ? String(cfg.max_resolution) : 'custom'}
                        onChange={e => {
                          if (e.target.value !== 'custom') patch({ max_resolution: Number(e.target.value) });
                        }}
                      >
                        {SEEDVR2_MAX_RESOLUTION_OPTIONS.map(([v, n]) => (
                          <option key={v} value={String(v)}>{n}</option>
                        ))}
                        {!maxResKnown && <option value="custom">自定义（{cfg.max_resolution}）</option>}
                      </select>
                      <input
                        aria-label="自定义最长边上限"
                        type="number"
                        min={0}
                        max={8192}
                        step={2}
                        placeholder="0 为不限"
                        value={maxResDraft}
                        onChange={e => setMaxResDraft(e.target.value)}
                        onBlur={e => {
                          const snapped = snapEven(e.target.value, 128, 8192, 0, true);
                          setMaxResDraft(String(snapped));
                          patch({ max_resolution: snapped });
                        }}
                      />
                    </div>
                  </Field>
                </div>
              )}
            </div>

            {/* Group 2: Detail & Color */}
            <div className="seedvr2-group">
              <button type="button" className="seedvr2-group-head" aria-expanded={openGroups.detail} onClick={() => toggleGroup('detail')}>
                <span>② 细节与色彩</span>
                <ChevronDown size={15} className={openGroups.detail ? 'rot-180' : ''} />
              </button>
              {openGroups.detail && (
                <div className="seedvr2-group-body stack" style={{ gap: '10px' }}>
                  <Field label={<LabelWithHelp text="色彩校正（color_correction）" docKey="color_correction" />}>
                    <select
                      aria-label="SeedVR2 色彩校正"
                      value={cfg.color_correction}
                      onChange={e => patch({ color_correction: e.target.value })}
                    >
                      {SEEDVR2_COLOR_OPTIONS.map(([v, n]) => (
                        <option key={v} value={v}>{n}</option>
                      ))}
                    </select>
                  </Field>

                  <div className="grid-two">
                    <Field label={<LabelWithHelp text={`输入微调噪声 (${cfg.input_noise_scale.toFixed(2)})`} docKey="input_noise_scale" />}>
                      <div className="seedvr2-slider-row">
                        <input
                          aria-label="输入微调噪声滑杆"
                          type="range"
                          min={0}
                          max={0.3}
                          step={0.01}
                          value={Math.min(0.3, cfg.input_noise_scale)}
                          onChange={e => patch({ input_noise_scale: Number(e.target.value) })}
                        />
                        <input
                          aria-label="输入微调噪声数值"
                          type="number"
                          min={0}
                          max={1}
                          step={0.01}
                          value={cfg.input_noise_scale}
                          onChange={e => patch({ input_noise_scale: Math.max(0, Math.min(1, Number(e.target.value) || 0)) })}
                        />
                      </div>
                      <div className="chips compact" style={{ margin: 0 }}>
                        {[0, 0.05, 0.08, 0.12].map(v => (
                          <button
                            key={v}
                            type="button"
                            className={Math.abs(cfg.input_noise_scale - v) < 1e-4 ? 'selected' : ''}
                            onClick={() => patch({ input_noise_scale: v })}
                          >
                            {v.toFixed(2)}{v === 0.08 ? ' 满血' : ''}
                          </button>
                        ))}
                      </div>
                    </Field>

                    <Field label={<LabelWithHelp text={`潜空间噪声 (${cfg.latent_noise_scale.toFixed(2)})`} docKey="latent_noise_scale" />}>
                      <div className="seedvr2-slider-row">
                        <input
                          aria-label="潜空间噪声滑杆"
                          type="range"
                          min={0}
                          max={0.2}
                          step={0.01}
                          value={Math.min(0.2, cfg.latent_noise_scale)}
                          onChange={e => patch({ latent_noise_scale: Number(e.target.value) })}
                        />
                        <input
                          aria-label="潜空间噪声数值"
                          type="number"
                          min={0}
                          max={1}
                          step={0.01}
                          value={cfg.latent_noise_scale}
                          onChange={e => patch({ latent_noise_scale: Math.max(0, Math.min(1, Number(e.target.value) || 0)) })}
                        />
                      </div>
                      <div className="chips compact" style={{ margin: 0 }}>
                        {[0, 0.03, 0.06, 0.1].map(v => (
                          <button
                            key={v}
                            type="button"
                            className={Math.abs(cfg.latent_noise_scale - v) < 1e-4 ? 'selected' : ''}
                            onClick={() => patch({ latent_noise_scale: v })}
                          >
                            {v.toFixed(2)}
                          </button>
                        ))}
                      </div>
                    </Field>
                  </div>
                </div>
              )}
            </div>

            {/* Group 3: VRAM & Tiling Strategy */}
            <div className="seedvr2-group">
              <button type="button" className="seedvr2-group-head" aria-expanded={openGroups.memory} onClick={() => toggleGroup('memory')}>
                <span>③ 显存与分块策略</span>
                <ChevronDown size={15} className={openGroups.memory ? 'rot-180' : ''} />
              </button>
              {openGroups.memory && (
                <div className="seedvr2-group-body stack" style={{ gap: '10px' }}>
                  <div className="grid-two">
                    <Field label={<LabelWithHelp text={`BlockSwap 层数 (${cfg.blocks_to_swap})`} docKey="blocks_to_swap" />}>
                      <div className="seedvr2-slider-row">
                        <input
                          aria-label="BlockSwap 层数滑杆"
                          type="range"
                          min={0}
                          max={36}
                          step={1}
                          value={cfg.blocks_to_swap}
                          onChange={e => patch({ blocks_to_swap: Number(e.target.value) })}
                        />
                        <input
                          aria-label="BlockSwap 层数数值"
                          type="number"
                          min={0}
                          max={36}
                          step={1}
                          value={cfg.blocks_to_swap}
                          onChange={e => patch({ blocks_to_swap: Math.max(0, Math.min(36, Math.round(Number(e.target.value) || 0))) })}
                        />
                      </div>
                      <div className="chips compact" style={{ margin: 0 }}>
                        {[0, 16, 32, 36].map(v => (
                          <button key={v} type="button" className={cfg.blocks_to_swap === v ? 'selected' : ''} onClick={() => patch({ blocks_to_swap: v })}>
                            {v}{v === 0 ? ' 全驻' : ''}
                          </button>
                        ))}
                      </div>
                    </Field>

                    <Field label={<LabelWithHelp text="卸载设备（offload_device）" docKey="offload_device" />}>
                      <select
                        aria-label="SeedVR2 卸载设备"
                        value={cfg.offload_device}
                        onChange={e => patch({ offload_device: e.target.value })}
                      >
                        {SEEDVR2_OFFLOAD_OPTIONS.map(([v, n]) => (
                          <option key={v} value={v}>{n}</option>
                        ))}
                      </select>
                    </Field>
                  </div>

                  <div className="grid-two">
                    <div className="seedvr2-check-row">
                      <label className="row" style={{ gap: '7px', cursor: 'pointer' }}>
                        <input
                          type="checkbox"
                          checked={cfg.swap_io_components}
                          onChange={e => patch({ swap_io_components: e.target.checked })}
                        />
                        <span>卸载 I/O 组件</span>
                      </label>
                      <HelpTip doc={SEEDVR2_FIELD_DOCS.swap_io_components} label="卸载 I/O 组件" />
                    </div>

                    <Field label={<LabelWithHelp text="注意力后端（attention_mode）" docKey="attention_mode" />}>
                      <select
                        aria-label="SeedVR2 注意力后端"
                        value={cfg.attention_mode}
                        onChange={e => patch({ attention_mode: e.target.value })}
                      >
                        {SEEDVR2_ATTENTION_OPTIONS.map(([v, n]) => (
                          <option key={v} value={v}>{n}</option>
                        ))}
                      </select>
                    </Field>
                  </div>

                  {/* VAE Encode Tiling */}
                  <div className="seedvr2-tile-block">
                    <div className="seedvr2-check-row">
                      <label className="row" style={{ gap: '7px', cursor: 'pointer' }}>
                        <input
                          type="checkbox"
                          checked={cfg.encode_tiled}
                          onChange={e => patch({ encode_tiled: e.target.checked })}
                        />
                        <strong>VAE 编码分块（encode_tiled）</strong>
                      </label>
                      <HelpTip doc={SEEDVR2_FIELD_DOCS.encode_tiled} label="VAE 编码分块" />
                    </div>
                    {cfg.encode_tiled && (
                      <div className="grid-two" style={{ marginTop: '8px' }}>
                        <Field label={<LabelWithHelp text="编码分块尺寸" docKey="tile_size" />}>
                          <select
                            aria-label="VAE 编码分块尺寸"
                            value={cfg.encode_tile_size}
                            onChange={e => patch({ encode_tile_size: Number(e.target.value) })}
                          >
                            {SEEDVR2_TILE_SIZE_OPTIONS.map(s => <option key={s} value={s}>{s} px</option>)}
                          </select>
                        </Field>
                        <Field label={<LabelWithHelp text="编码分块重叠" docKey="tile_overlap" />}>
                          <select
                            aria-label="VAE 编码分块重叠"
                            value={cfg.encode_tile_overlap}
                            onChange={e => patch({ encode_tile_overlap: Number(e.target.value) })}
                          >
                            {SEEDVR2_TILE_OVERLAP_OPTIONS.filter(o => o < cfg.encode_tile_size).map(o => <option key={o} value={o}>{o} px</option>)}
                          </select>
                        </Field>
                      </div>
                    )}
                  </div>

                  {/* VAE Decode Tiling */}
                  <div className="seedvr2-tile-block">
                    <div className="seedvr2-check-row">
                      <label className="row" style={{ gap: '7px', cursor: 'pointer' }}>
                        <input
                          type="checkbox"
                          checked={cfg.decode_tiled}
                          onChange={e => patch({ decode_tiled: e.target.checked })}
                        />
                        <strong>VAE 解码分块（decode_tiled）</strong>
                      </label>
                      <HelpTip doc={SEEDVR2_FIELD_DOCS.decode_tiled} label="VAE 解码分块" />
                    </div>
                    {cfg.decode_tiled && (
                      <div className="grid-two" style={{ marginTop: '8px' }}>
                        <Field label={<LabelWithHelp text="解码分块尺寸" docKey="tile_size" />}>
                          <select
                            aria-label="VAE 解码分块尺寸"
                            value={cfg.decode_tile_size}
                            onChange={e => patch({ decode_tile_size: Number(e.target.value) })}
                          >
                            {SEEDVR2_TILE_SIZE_OPTIONS.map(s => <option key={s} value={s}>{s} px</option>)}
                          </select>
                        </Field>
                        <Field label={<LabelWithHelp text="解码分块重叠" docKey="tile_overlap" />}>
                          <select
                            aria-label="VAE 解码分块重叠"
                            value={cfg.decode_tile_overlap}
                            onChange={e => patch({ decode_tile_overlap: Number(e.target.value) })}
                          >
                            {SEEDVR2_TILE_OVERLAP_OPTIONS.filter(o => o < cfg.decode_tile_size).map(o => <option key={o} value={o}>{o} px</option>)}
                          </select>
                        </Field>
                      </div>
                    )}
                  </div>
                </div>
              )}
            </div>

            {/* Group 4: Video Temporal Params */}
            {isVideo && (
              <div className="seedvr2-group">
                <button type="button" className="seedvr2-group-head" aria-expanded={openGroups.video} onClick={() => toggleGroup('video')}>
                  <span>④ 视频时序与导出参数</span>
                  <ChevronDown size={15} className={openGroups.video ? 'rot-180' : ''} />
                </button>
                {openGroups.video && (
                  <div className="seedvr2-group-body stack" style={{ gap: '10px' }}>
                    <Field label={<LabelWithHelp text="时序批帧数（严格 4n+1）" docKey="frame_batch_size" />}>
                      <select
                        aria-label="时序批大小"
                        value={cfg.frame_batch_size}
                        onChange={e => patch({ frame_batch_size: Number(e.target.value) })}
                      >
                        {SEEDVR2_VIDEO_BATCH_OPTIONS.map(([v, n]) => (
                          <option key={v} value={v}>{n}</option>
                        ))}
                        {!SEEDVR2_VIDEO_BATCH_OPTIONS.some(([v]) => v === cfg.frame_batch_size) && (
                          <option value={cfg.frame_batch_size}>{cfg.frame_batch_size} 帧（自定义 4n+1）</option>
                        )}
                      </select>
                    </Field>

                    <div className="grid-two">
                      <Field label={<LabelWithHelp text="批次重叠帧（temporal_overlap）" docKey="temporal_overlap" />}>
                        <select
                          aria-label="批次重叠帧"
                          value={cfg.temporal_overlap}
                          onChange={e => patch({ temporal_overlap: Number(e.target.value) })}
                        >
                          {[0, 1, 2, 3, 4, 6, 8].filter(v => v < cfg.frame_batch_size).map(v => (
                            <option key={v} value={v}>
                              {v === 0 ? '0 帧（关闭）' : `${v} 帧${v === 3 ? '（推荐）' : ''}`}
                            </option>
                          ))}
                        </select>
                      </Field>

                      <Field label={<LabelWithHelp text="前置缓冲帧（prepend_frames）" docKey="prepend_frames" />}>
                        <select
                          aria-label="前置缓冲帧"
                          value={cfg.prepend_frames}
                          onChange={e => patch({ prepend_frames: Number(e.target.value) })}
                        >
                          {[0, 1, 2, 4, 6, 8].map(v => (
                            <option key={v} value={v}>
                              {v === 0 ? '0 帧（关闭）' : `${v} 帧${v === 2 ? '（推荐）' : ''}`}
                            </option>
                          ))}
                        </select>
                      </Field>
                    </div>

                    <div className="seedvr2-check-row">
                      <label className="row" style={{ gap: '7px', cursor: 'pointer' }}>
                        <input
                          type="checkbox"
                          checked={cfg.uniform_batch_size}
                          onChange={e => patch({ uniform_batch_size: e.target.checked })}
                        />
                        <span>尾批均匀补齐（uniform_batch_size）</span>
                      </label>
                      <HelpTip doc={SEEDVR2_FIELD_DOCS.uniform_batch_size} label="尾批均匀补齐" />
                    </div>

                    {showCrf && (
                      <Field label={<LabelWithHelp text="视频导出画质（H.264 CRF）" docKey="video_crf" />}>
                        <select
                          aria-label="导出画质"
                          value={cfg.video_crf ?? 15}
                          onChange={e => patch({ video_crf: Number(e.target.value) })}
                        >
                          {videoCrfOptions.map(([v, n]) => (
                            <option key={v} value={v}>{n}</option>
                          ))}
                        </select>
                      </Field>
                    )}
                  </div>
                )}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
