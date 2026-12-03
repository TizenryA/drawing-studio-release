import React, { useState, useEffect, useRef } from 'react';
import {
  Sparkles, Power, RefreshCw, RotateCcw, Copy, Check, Terminal,
  Send, Square, Trash2, KeyRound, Coins, Cpu, AlertTriangle, ChevronDown,
} from 'lucide-react';
import { IS_DEMO, api, post, patch, enc } from '../api';
import { Button, ErrorBox, Field, Section, Status, Fold } from '../ui';
import { formatCu } from '../taskData';
import {
  LLM_GPU_VRAM_GB,
  buildOpenAiSnippets,
  getLlmViewState,
  getLlmVramWarning,
  splitThinkContent,
} from '../llmState';

const GPU_HINTS = {
  L4: '24 GB 显存 · Qwen3.8-27B Q4 首推',
  A100: '40 GB 显存 · 可跑 Q5 / Q8_0',
  A100_80GB: '80 GB 显存 · 超长上下文',
  H100: '80 GB 显存 · 旗舰吞吐',
  G4: '96 GB 显存 · 最大显存',
  V100: '16 GB 显存 · 仅适合小量化',
  T4: '16 GB 显存 · 仅适合 Q2/Q3',
};

const CTX_OPTIONS = [8192, 16384, 32768, 49152, 65536, 131072];

const FALLBACK_DEFAULT_CONFIG = {
  preset_id: 'huihui-qwen3.8-27b-ud-q4-k-xl',
  repo_id: 'huihui-ai/Huihui-Qwen3.8-27B-abliterated-GGUF',
  filename: 'Huihui-Qwen3.8-27B-abliterated-UD-Q4_K_XL.gguf',
  mmproj_filename: 'mmproj-model-bf16.gguf',
  model_alias: 'qwen3.8-27b-uncensored',
  gpu: 'L4',
  mode: 'temporary',
  idle_minutes: 60,
  ctx_size: 32768,
  kv_cache_type: 'q8_0',
  parallel: 2,
  gpu_layers: 999,
  enable_thinking: true,
  enable_vision: false,
  hf_token: '',
  account_id: '',
  gpu_strategy: 'single',
  fallback_gpus: ['L4', 'A100', 'H100', 'G4'],
  min_vram_gb: 24,
  auto_retry: false,
  max_retries: 20,
  retry_interval: 30,
};

function formatUptime(seconds) {
  if (!seconds || seconds <= 0) return '未运行';
  const s = Math.floor(seconds);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  return h > 0 ? `${h} 小时 ${m} 分钟` : `${m} 分钟 ${s % 60} 秒`;
}

export default function LlmStudio({
  llmRuntime,
  llmError,
  llmPresets,
  cuSummary,
  settings,
  runtime,
  refresh,
  setNotice,
  openSettings,
}) {
  const presets = llmPresets?.presets || [];
  const serverCfg = llmRuntime?.config || llmPresets?.default_config || FALLBACK_DEFAULT_CONFIG;

  const [form, setForm] = useState(() => ({ ...FALLBACK_DEFAULT_CONFIG, ...serverCfg, hf_token: '' }));
  const [dirty, setDirty] = useState(false);
  const [showCustomFields, setShowCustomFields] = useState(false);

  const [gpus, setGpus] = useState([]);
  const [gpuInfo, setGpuInfo] = useState(null);
  const [gpuError, setGpuError] = useState('');
  const [busy, setBusy] = useState('');
  const [error, setError] = useState('');
  const [nowSec, setNowSec] = useState(() => Math.floor(Date.now() / 1000));

  const [logs, setLogs] = useState(null);
  const [serverLog, setServerLog] = useState('');

  const [snippetTab, setSnippetTab] = useState('curl');
  const [copiedKey, setCopiedKey] = useState('');

  // Chat playground state
  const [systemPrompt, setSystemPrompt] = useState('你是一个直率、有帮助且不受多余限制的 AI 助手。');
  const [temperature, setTemperature] = useState(0.7);
  const [maxTokens, setMaxTokens] = useState(2048);
  const [messages, setMessages] = useState([]);
  const [chatInput, setChatInput] = useState('');
  const [streaming, setStreaming] = useState(false);
  const [chatError, setChatError] = useState('');
  const [chatStats, setChatStats] = useState(null);
  const abortRef = useRef(null);
  const chatBottomRef = useRef(null);

  useEffect(() => {
    if (!dirty && llmRuntime?.config) {
      setForm(prev => ({
        ...FALLBACK_DEFAULT_CONFIG,
        ...llmRuntime.config,
        hf_token: prev.hf_token || '',
      }));
    }
  }, [llmRuntime?.config, dirty]);

  const colabAccounts = Array.isArray(settings?.colab_accounts) && settings.colab_accounts.length
    ? settings.colab_accounts
    : [{ id: 'default', label: '主账号 (default)', configured: !!settings?.colab_configured, account_email: settings?.colab_account_email || '' }];

  const targetAccount = form.account_id || llmRuntime?.colab_account || settings?.active_colab_account || 'default';

  const loadGpus = async (accId = null) => {
    try {
      const target = accId || targetAccount || '';
      const q = target ? `?account_id=${enc(target)}` : '';
      const res = await api('/api/llm/runtime/gpus' + q);
      const list = Array.isArray(res) ? res : (res.gpus || []);
      setGpus(list);
      if (!Array.isArray(res) && res) setGpuInfo(res);
      setGpuError('');
    } catch (e) {
      setGpuError(e.message);
    }
  };

  useEffect(() => {
    loadGpus();
    const listener = () => loadGpus();
    window.addEventListener('studio:refresh', listener);
    return () => window.removeEventListener('studio:refresh', listener);
  }, []);

  const {
    uncertain,
    isUnknown,
    isDisconnected,
    isWaitingCapacity,
    active,
    ready,
    canStart,
    needsReset,
    statusSubtitle,
    showMemory,
    memoryPercent,
  } = getLlmViewState(llmRuntime, llmError);

  useEffect(() => {
    if (!isWaitingCapacity) return undefined;
    setNowSec(Math.floor(Date.now() / 1000));
    const timer = setInterval(() => setNowSec(Math.floor(Date.now() / 1000)), 1000);
    return () => clearInterval(timer);
  }, [isWaitingCapacity]);

  const selectedPreset = presets.find(p => p.id === form.preset_id) || null;
  const vramWarn = getLlmVramWarning({
    gpu: form.gpu,
    modelSizeGb: selectedPreset?.size_gb ?? 16.2,
    mmprojGb: selectedPreset?.mmproj_gb ?? 0.87,
    enableVision: form.enable_vision,
    ctxSize: form.ctx_size,
    kvCacheType: form.kv_cache_type,
  });

  const updateField = (key, val) => {
    setDirty(true);
    setForm(old => ({ ...old, [key]: val }));
  };

  const selectPreset = nextId => {
    setDirty(true);
    if (nextId === 'custom') {
      setForm(old => ({ ...old, preset_id: 'custom' }));
      setShowCustomFields(true);
      return;
    }
    const preset = presets.find(p => p.id === nextId);
    if (!preset) return;
    setForm(old => ({
      ...old,
      preset_id: preset.id,
      repo_id: preset.repo_id,
      filename: preset.filename,
      mmproj_filename: preset.mmproj_filename || '',
      model_alias: preset.model_alias,
      ctx_size: preset.default_ctx_size || old.ctx_size,
      gpu: old.gpu || preset.recommended_gpu || 'L4',
    }));
  };

  const buildConfigPayload = () => {
    const payload = {
      preset_id: form.preset_id,
      repo_id: form.repo_id,
      filename: form.filename,
      mmproj_filename: form.mmproj_filename || '',
      model_alias: form.model_alias,
      gpu: form.gpu || 'L4',
      mode: form.mode || 'temporary',
      idle_minutes: Number(form.idle_minutes) || 60,
      ctx_size: Number(form.ctx_size) || 32768,
      kv_cache_type: form.kv_cache_type || 'q8_0',
      parallel: Number(form.parallel) || 2,
      gpu_layers: form.gpu_layers === '' ? 999 : Number(form.gpu_layers),
      enable_thinking: Boolean(form.enable_thinking),
      enable_vision: Boolean(form.enable_vision),
      account_id: form.account_id || '',
      gpu_strategy: form.gpu_strategy || 'single',
      fallback_gpus: form.gpu_strategy === 'fallback' ? effectiveFallbackGpus : (form.fallback_gpus || ['L4', 'A100', 'H100', 'G4']),
      min_vram_gb: form.gpu_strategy === 'fallback' ? (Number(form.min_vram_gb) || 0) : 0,
      auto_retry: Boolean(form.auto_retry),
      max_retries: form.auto_retry ? Math.max(1, Number(form.max_retries) || 20) : 0,
      retry_interval: Math.max(15, Number(form.retry_interval) || 30),
    };
    if (form.hf_token && form.hf_token.trim()) {
      payload.hf_token = form.hf_token.trim();
    }
    return payload;
  };

  const gpuVram = id => {
    const found = gpus.find(g => g.id === id);
    return LLM_GPU_VRAM_GB[id] ?? found?.memory ?? 0;
  };
  const allGpuIds = gpus.length ? gpus.map(g => g.id).filter(Boolean) : ['L4', 'A100', 'H100', 'G4', 'T4'];
  const effectiveFallbackGpus = [form.gpu, ...(form.fallback_gpus || []).filter(id => id && id !== form.gpu)]
    .filter(Boolean)
    .filter(id => id === form.gpu || !allGpuIds.length || allGpuIds.includes(id))
    .filter(id => !form.min_vram_gb || gpuVram(id) === 0 || gpuVram(id) >= Number(form.min_vram_gb));

  const toggleFallbackGpu = id => {
    if (!id || id === form.gpu) return;
    setDirty(true);
    setForm(old => {
      const cur = Array.isArray(old.fallback_gpus) ? old.fallback_gpus : [];
      return {
        ...old,
        fallback_gpus: cur.includes(id) ? cur.filter(x => x !== id) : [...cur, id],
      };
    });
  };

  const saveConfig = async () => {
    setBusy('save');
    setError('');
    try {
      const res = await patch('/api/llm/config', buildConfigPayload());
      if (res?.config) {
        setForm(prev => ({ ...FALLBACK_DEFAULT_CONFIG, ...res.config, hf_token: '' }));
      }
      setDirty(false);
      setNotice?.('大模型配置已保存');
      await refresh(['llm_runtime']);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy('');
    }
  };

  const action = async (name, body = null) => {
    setBusy(name);
    setError('');
    try {
      await post('/api/llm/runtime/' + name, body ?? {});
      if (name === 'start') setDirty(false);
      await refresh(['llm_runtime', 'cu_summary', 'runtime']);
      loadGpus();
    } catch (e) {
      setError(e.message);
      await refresh(['llm_runtime']);
    } finally {
      setBusy('');
    }
  };

  const copyText = async (key, text) => {
    try {
      await navigator.clipboard.writeText(text);
      setCopiedKey(key);
      setTimeout(() => setCopiedKey(k => (k === key ? '' : k)), 1800);
      setNotice?.('已复制到剪贴板');
    } catch {
      setError('剪贴板写入失败，请手动选中复制');
    }
  };

  // Split CU metrics
  const breakdown = llmRuntime?.cu_breakdown || cuSummary?.scopes || {};
  const llmScope = breakdown.llm || {};
  const imgScope = breakdown.image || {};
  const balance = llmRuntime?.quota?.balance ?? gpuInfo?.balance ?? runtime?.quota?.balance;
  const llmSessionCu = llmRuntime?.session_cu_used ?? llmScope.session_cu_used;
  const llmRate = llmRuntime?.rate_hourly ?? llmScope.rate_hourly ?? 0;
  const llmTotalCu = llmRuntime?.total_cu_used ?? llmScope.total_cu_used ?? 0;
  const imgSessionCu = imgScope.session_cu_used ?? runtime?.session_cu_used;
  const imgRate = imgScope.rate_hourly ?? runtime?.rate_hourly ?? 0;
  const imgTotalCu = imgScope.total_cu_used ?? runtime?.total_cu_used ?? 0;
  const sharedAccount = Boolean(llmRuntime?.shared_account || llmScope.shared_account);

  const waitRemainSec = isWaitingCapacity && llmRuntime?.next_retry_at
    ? Math.max(0, Math.ceil(llmRuntime.next_retry_at - nowSec))
    : 0;

  const steps = ['分配 L4 / GPU', '安装 llama-server', '拉取 GGUF 权重', '加载模型至显存', 'OpenAI API 就绪'];
  const at = ({
    waiting_for_capacity: 0,
    allocating: 0,
    bootstrapping: 1,
    downloading_binary: 1,
    downloading_model: 2,
    starting_llm: 3,
    ready: 4,
  })[llmRuntime?.state] ?? -1;

  const origin = typeof window !== 'undefined' ? window.location.origin : 'https://drawing.tizenty.xyz';
  const activeModelAlias = llmRuntime?.model_alias || form.model_alias || 'qwen3.8-27b-uncensored';
  const snippets = buildOpenAiSnippets({ origin, basePath: '/api/llm/v1', modelAlias: activeModelAlias });
  const unifiedSnippets = buildOpenAiSnippets({ origin, basePath: '/v1', modelAlias: activeModelAlias });

  const sendChat = async e => {
    e?.preventDefault();
    const promptText = chatInput.trim();
    if (!promptText || streaming) return;
    setChatError('');
    setChatStats(null);

    const userMsg = { role: 'user', content: promptText };
    const nextHistory = [...messages, userMsg];
    setMessages([...nextHistory, { role: 'assistant', content: '', pending: true }]);
    setChatInput('');
    setStreaming(true);

    const reqMessages = [];
    if (systemPrompt.trim()) {
      reqMessages.push({ role: 'system', content: systemPrompt.trim() });
    }
    for (const m of nextHistory) {
      reqMessages.push({ role: m.role, content: m.content });
    }

    if (IS_DEMO) {
      const demoReply = '<think>在演示模式下模拟 Qwen3.8-27B 无审核版思考输出。</think>\n你好！我是部署在 Colab L4 上的 `Qwen3.8-27B-abliterated` 模型，当前处于前端演示模式，真实部署后将通过 OpenAI 流式接口实时返回推理内容。';
      setMessages([...nextHistory, { role: 'assistant', content: demoReply }]);
      setStreaming(false);
      return;
    }

    const controller = new AbortController();
    abortRef.current = controller;
    const t0 = performance.now();
    let tokenChunks = 0;

    try {
      const resp = await fetch('/api/llm/v1/chat/completions', {
        method: 'POST',
        credentials: 'include',
        signal: controller.signal,
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          model: activeModelAlias,
          messages: reqMessages,
          temperature: Number(temperature) || 0.7,
          max_tokens: Number(maxTokens) || 2048,
          stream: true,
        }),
      });
      if (!resp.ok) {
        let msg = `请求失败（HTTP ${resp.status}）`;
        try {
          const j = await resp.json();
          msg = j?.error?.message || j?.detail || msg;
        } catch {}
        throw new Error(msg);
      }

      const reader = resp.body?.getReader();
      if (!reader) throw new Error('浏览器不支持流式读取响应');
      const decoder = new TextDecoder('utf-8');
      let buf = '';
      let fullText = '';
      let inReasoningField = false;

      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buf += decoder.decode(value, { stream: true });
        const lines = buf.split('\n');
        buf = lines.pop() || '';
        for (const rawLine of lines) {
          const line = rawLine.trim();
          if (!line.startsWith('data:')) continue;
          const payload = line.slice(5).trim();
          if (payload === '[DONE]') continue;
          try {
            const parsed = JSON.parse(payload);
            const delta = parsed?.choices?.[0]?.delta;
            const reasoning = delta?.reasoning_content || '';
            const content = delta?.content || '';
            let changed = false;
            if (reasoning) {
              if (!inReasoningField) {
                fullText += '<think>';
                inReasoningField = true;
              }
              fullText += reasoning;
              changed = true;
            }
            if (content) {
              if (inReasoningField) {
                fullText += '</think>';
                inReasoningField = false;
              }
              fullText += content;
              changed = true;
            }
            if (changed) {
              tokenChunks += 1;
              setMessages(prev => {
                const copy = [...prev];
                copy[copy.length - 1] = { role: 'assistant', content: fullText, pending: true };
                return copy;
              });
            }
          } catch {}
        }
      }
      if (inReasoningField) {
        fullText += '</think>';
      }

      const elapsedSec = Math.max(0.1, (performance.now() - t0) / 1000);
      setMessages(prev => {
        const copy = [...prev];
        if (copy.length) copy[copy.length - 1] = { role: 'assistant', content: fullText || '（空响应）', pending: false };
        return copy;
      });
      setChatStats({
        elapsedSec: elapsedSec.toFixed(1),
        speed: (tokenChunks / elapsedSec).toFixed(1),
      });
      refresh(['llm_runtime']);
    } catch (err) {
      if (err.name === 'AbortError') {
        setMessages(prev => {
          const copy = [...prev];
          if (copy.length) copy[copy.length - 1] = { ...copy[copy.length - 1], pending: false };
          return copy;
        });
      } else {
        setChatError(err.message);
        setMessages(prev => prev.slice(0, -1));
      }
    } finally {
      abortRef.current = null;
      setStreaming(false);
    }
  };

  useEffect(() => {
    chatBottomRef.current?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
  }, [messages.length]);

  const resetCuTotals = async () => {
    if (!confirm('确定清零历史累计 CU 统计与会话记录吗？（不影响当前运行中的实例）')) return;
    try {
      await post('/api/cu/reset-totals', {});
      setNotice?.('已重置分账累计统计');
      await refresh(['llm_runtime', 'runtime', 'cu_summary']);
    } catch (e) {
      setError(e.message);
    }
  };

  const combinedHistory = [
    ...(llmScope.history || []).map(item => ({ ...item, scopeLabel: '大模型', scopeKey: 'llm' })),
    ...(imgScope.history || []).map(item => ({ ...item, scopeLabel: '生图', scopeKey: 'image' })),
  ].sort((a, b) => (Number(b.ended_at) || 0) - (Number(a.ended_at) || 0));

  return (
    <div className="machine-layout">
      <div className="stack">
        {settings?.colab_configured === false && (
          <div className="machine-auth-alert" role="status">
            <span>尚未绑定 Google Colab 账号，开机前需先完成 OAuth 授权或导入凭据。</span>
            {openSettings && (
              <Button primary className="mini-btn" onClick={openSettings}>
                前往设置完成授权
              </Button>
            )}
          </div>
        )}

        <section className="machine-card">
          <div className="row between wrap" style={{ gap: '8px' }}>
            <div className="row" style={{ gap: '8px' }}>
              <Status state={llmRuntime?.state || 'off'} />
              {sharedAccount && <span className="cu-compare-pill">同号双开 · 已独立分账</span>}
            </div>
            <Button className="mini-btn" onClick={() => { loadGpus(); refresh(['llm_runtime', 'cu_summary', 'runtime']); }}>
              <RefreshCw size={13} />
              刷新额度与状态
            </Button>
          </div>

          <h2>
            {activeModelAlias}
            <span className="muted" style={{ fontSize: '14px', fontWeight: 500, marginLeft: '8px' }}>
              · {llmRuntime?.actual_gpu || llmRuntime?.gpu || form.gpu || 'L4'}
            </span>
          </h2>
          <p className="muted">{statusSubtitle}</p>

          {isWaitingCapacity && (
            <div className="waiting-banner" role="status">
              <div className="row between wrap" style={{ gap: '8px' }}>
                <div>
                  <strong>
                    大模型排队抢卡中 · 第 {llmRuntime?.retry_attempt || 0}/{llmRuntime?.retry_max || 0} 轮
                  </strong>
                  <div className="muted small">
                    当前目标：{llmRuntime?.current_target_gpu || llmRuntime?.gpu || 'L4'}
                    {llmRuntime?.next_retry_at ? ` · 下次探测：${waitRemainSec}s` : ''}
                  </div>
                </div>
                <Button className="mini-btn" onClick={() => action('stop')} disabled={!!busy}>
                  <Power size={14} />
                  {busy === 'stop' ? '正在停止…' : '停止抢卡'}
                </Button>
              </div>
            </div>
          )}

          {/* 4 Split-CU KPI cards */}
          <div className="machine-metrics-grid">
            <div className="kpi-card">
              <small><Coins size={12} style={{ verticalAlign: '-2px', marginRight: '4px' }} />账号总剩余额度</small>
              <strong>{balance != null ? formatCu(balance) : '—'}</strong>
              <span>
                {gpuInfo?.assignments_count != null
                  ? `活跃实例 ${gpuInfo.assignments_count} 个${sharedAccount ? '（含生图）' : ''}`
                  : 'Colab Compute Units'}
              </span>
            </div>

            <div className="kpi-card">
              <small><Sparkles size={12} style={{ verticalAlign: '-2px', marginRight: '4px' }} />大模型独立消耗</small>
              <strong>
                {llmSessionCu != null && llmSessionCu > 0
                  ? formatCu(llmSessionCu)
                  : llmRate > 0
                    ? `${Number(llmRate).toFixed(2)} CU/h`
                    : `${Number(llmTotalCu || 0).toFixed(2)} CU 累计`}
              </strong>
              <span>
                {llmRate > 0
                  ? `费率 ${Number(llmRate).toFixed(2)} CU/h · 累计 ${Number(llmTotalCu || 0).toFixed(2)} CU`
                  : `累计 ${Number(llmTotalCu || 0).toFixed(2)} CU（独立计数）`}
              </span>
            </div>

            <div className="kpi-card">
              <small><Cpu size={12} style={{ verticalAlign: '-2px', marginRight: '4px' }} />生图独立消耗（对照）</small>
              <strong>
                {imgSessionCu != null && imgSessionCu > 0
                  ? formatCu(imgSessionCu)
                  : `${Number(imgTotalCu || 0).toFixed(2)} CU 累计`}
              </strong>
              <span>
                {imgScope.active
                  ? `生图运行中（${imgScope.gpu || runtime?.gpu || 'GPU'} · ${Number(imgRate || 0).toFixed(2)} CU/h）`
                  : `生图未开机 · 累计 ${Number(imgTotalCu || 0).toFixed(2)} CU`}
              </span>
            </div>

            <div className="kpi-card">
              <small>{isDisconnected ? '本次累计运行' : '大模型运行时长与请求'}</small>
              <strong>{formatUptime(llmRuntime?.uptime)}</strong>
              <span>
                累计请求 {llmRuntime?.request_count ?? 0} 次 · {(form.mode || 'temporary') === 'temporary' ? `空闲 ${form.idle_minutes ?? 60} 分关机` : '持久模式'}
              </span>
            </div>
          </div>

          <div className="memory-label">
            <span>大模型显存使用</span>
            <strong>
              {showMemory
                ? `${(llmRuntime.memory_used / 1073741824).toFixed(1)} / ${llmRuntime.memory_total ? (llmRuntime.memory_total / 1073741824).toFixed(1) : '—'} GB`
                : '— / — GB'}
            </strong>
          </div>
          <progress max="100" value={memoryPercent} style={{ marginBottom: '14px' }} />

          <ErrorBox error={error || llmRuntime?.error} />

          <div className="row actions wrap">
            {!active && !needsReset && (
              <Button
                primary
                onClick={() => action('start', buildConfigPayload())}
                disabled={!canStart || !form.gpu || !!busy}
              >
                <Power size={17} />
                {busy === 'start' ? '正在申请…' : uncertain ? '正在确认状态…' : `启动 ${form.gpu || 'L4'} 大模型服务`}
              </Button>
            )}
            {active && (
              <Button
                onClick={() => {
                  if (isWaitingCapacity || confirm('关闭大模型运行时将停止 OpenAI API，不会影响生图机器。确定关闭？')) {
                    action('stop');
                  }
                }}
                disabled={!!busy || uncertain}
              >
                <Power size={17} />
                {busy === 'stop' ? '正在停止…' : isWaitingCapacity ? '停止抢卡' : '关闭大模型'}
              </Button>
            )}
            {needsReset && (
              <Button primary={!active} onClick={() => action('reset')} disabled={!!busy}>
                <RotateCcw size={16} />
                {busy === 'reset' ? '正在复位…' : '安全复位（不影响生图）'}
              </Button>
            )}
            {ready && (
              <Button onClick={() => action('restart')} disabled={!!busy || uncertain}>
                <RefreshCw size={16} />
                重启 llama-server
              </Button>
            )}
          </div>
        </section>

        <Section
          title="模型与算力配置"
          action={(
            <Button className="mini-btn" onClick={saveConfig} disabled={!!busy || active}>
              {busy === 'save' ? '保存中…' : '保存配置'}
            </Button>
          )}
        >
          <ErrorBox error={gpuError} retry={() => loadGpus()} />

          <Field label="算力账号（Colab）" hint="可与生图共用同一个账号（如 account4），两边额度分别独立核算">
            <select
              value={targetAccount}
              onChange={e => {
                updateField('account_id', e.target.value);
                loadGpus(e.target.value);
              }}
              disabled={active && !isUnknown}
            >
              {colabAccounts.map(acc => (
                <option key={acc.id} value={acc.id}>
                  {acc.label || acc.id}
                  {acc.account_email ? ` · ${acc.account_email}` : ''}
                  {acc.configured ? ' · 已授权' : ' · 未绑定'}
                </option>
              ))}
            </select>
          </Field>

          <Field label="GPU 型号（默认 L4 24GB）">
            <select value={form.gpu} onChange={e => updateField('gpu', e.target.value)} disabled={active && !isUnknown}>
              {(gpus.length ? gpus : Object.keys(LLM_GPU_VRAM_GB).map(id => ({ id, name: id }))).map(g => {
                const id = typeof g === 'string' ? g : (g.id || g.name);
                const hint = GPU_HINTS[String(id).toUpperCase()];
                return (
                  <option key={id} value={id} disabled={g.available === false || g.eligible === false}>
                    {id}{hint ? ` · ${hint}` : ''}
                  </option>
                );
              })}
            </select>
          </Field>

          <Field
            label="模型预设（Hugging Face GGUF）"
            hint={selectedPreset ? `${selectedPreset.notes} · 权重约 ${selectedPreset.size_gb} GB` : '支持填写任意公开或私有 Hugging Face GGUF 仓库'}
          >
            <select value={form.preset_id} onChange={e => selectPreset(e.target.value)} disabled={active}>
              {presets.map(p => (
                <option key={p.id} value={p.id}>{p.label}</option>
              ))}
              <option value="custom">自定义 Hugging Face GGUF 仓库…</option>
            </select>
          </Field>

          <div className={`vram-meter-bar tone-${vramWarn.level}`} role="status">
            <AlertTriangle size={15} />
            <span>{vramWarn.message}</span>
          </div>

          <div className="grid-two">
            <Field label="上下文长度（ctx_size）">
              <select value={form.ctx_size} onChange={e => updateField('ctx_size', Number(e.target.value))} disabled={active}>
                {CTX_OPTIONS.map(v => (
                  <option key={v} value={v}>{(v / 1024).toFixed(0)}K ({v})</option>
                ))}
              </select>
            </Field>
            <Field label="KV 缓存精度">
              <select value={form.kv_cache_type} onChange={e => updateField('kv_cache_type', e.target.value)} disabled={active}>
                <option value="q8_0">Q8_0（推荐 · 省显存近无损）</option>
                <option value="q4_0">Q4_0（极限长上下文）</option>
                <option value="f16">FP16（最高精度 · 占显存多）</option>
              </select>
            </Field>
          </div>

          <div className="grid-two">
            <Field label="并发槽位（parallel）">
              <input
                type="number"
                min={1}
                max={16}
                value={form.parallel}
                disabled={active}
                onChange={e => updateField('parallel', Math.max(1, Math.min(16, Number(e.target.value) || 1)))}
              />
            </Field>
            <Field label="空闲自动关机（分钟）">
              <input
                type="number"
                min={1}
                max={1440}
                value={form.idle_minutes}
                disabled={active || form.mode === 'persistent'}
                onChange={e => updateField('idle_minutes', Math.max(1, Math.min(1440, Number(e.target.value) || 60)))}
              />
            </Field>
          </div>

          <div className="row wrap" style={{ gap: '16px', margin: '6px 0' }}>
            <label className="row" style={{ gap: '7px', cursor: active ? 'not-allowed' : 'pointer' }}>
              <input
                type="checkbox"
                checked={!!form.enable_thinking}
                disabled={active}
                onChange={e => updateField('enable_thinking', e.target.checked)}
              />
              <span>启用思考链（Thinking）</span>
            </label>
            <label className="row" style={{ gap: '7px', cursor: active ? 'not-allowed' : 'pointer' }}>
              <input
                type="checkbox"
                checked={!!form.enable_vision}
                disabled={active}
                onChange={e => updateField('enable_vision', e.target.checked)}
              />
              <span>挂载多模态视觉（mmproj，约 +0.9 GB）</span>
            </label>
          </div>

          <div className="mode-options">
            {[
              ['temporary', '临时模式', `大模型独立空闲 ${form.idle_minutes ?? 60} 分钟自动关闭，不影响生图`],
              ['persistent', '持久模式', '不自动空闲关机（仍受 Colab 单次最长寿命限制，用完请手动关闭）'],
            ].map(([v, n, d]) => (
              <label key={v} className={`choice ${form.mode === v ? 'selected' : ''}`}>
                <input
                  type="radio"
                  name="llm-runtime-mode"
                  value={v}
                  checked={form.mode === v}
                  onChange={() => updateField('mode', v)}
                  disabled={active}
                />
                <span>
                  <strong>{n}</strong>
                  <small>{d}</small>
                </span>
              </label>
            ))}
          </div>

          <div className="capacity-policy-box">
            <Field label="抢卡策略" hint="固定单卡严格只抢 L4 等指定型号；自动轮询可在无空闲 L4 时尝试备用大卡">
              <div className="strategy-tabs" role="radiogroup" aria-label="大模型抢卡策略">
                <button
                  type="button"
                  role="radio"
                  aria-checked={form.gpu_strategy === 'single'}
                  className={form.gpu_strategy === 'single' ? 'active' : ''}
                  disabled={active && !isUnknown}
                  onClick={() => updateField('gpu_strategy', 'single')}
                >
                  仅抢指定卡
                </button>
                <button
                  type="button"
                  role="radio"
                  aria-checked={form.gpu_strategy === 'fallback'}
                  className={form.gpu_strategy === 'fallback' ? 'active' : ''}
                  disabled={active && !isUnknown}
                  onClick={() => updateField('gpu_strategy', 'fallback')}
                >
                  自动轮询候选卡
                </button>
              </div>
            </Field>

            {form.gpu_strategy === 'fallback' && (
              <div className="stack" style={{ gap: '8px', marginTop: '8px' }}>
                <Field label="候选 GPU 序列">
                  <div className="fallback-gpu-list">
                    {allGpuIds.map(id => {
                      const vram = gpuVram(id);
                      const isPrimary = id === form.gpu;
                      const checked = isPrimary || (form.fallback_gpus || []).includes(id);
                      return (
                        <label key={id} className={`fallback-gpu-chip${checked ? ' checked' : ''}`}>
                          <input
                            type="checkbox"
                            checked={checked}
                            disabled={isPrimary || (active && !isUnknown)}
                            onChange={() => toggleFallbackGpu(id)}
                          />
                          <span>{id}</span>
                          {vram > 0 && <small>{vram}GB</small>}
                        </label>
                      );
                    })}
                  </div>
                </Field>
              </div>
            )}

            <div className="retry-row" style={{ marginTop: '8px' }}>
              <label className="row" style={{ gap: '8px', cursor: active && !isUnknown ? 'not-allowed' : 'pointer' }}>
                <input
                  type="checkbox"
                  checked={!!form.auto_retry}
                  disabled={active && !isUnknown}
                  onChange={e => updateField('auto_retry', e.target.checked)}
                />
                <span>无空闲卡时自动排队抢卡</span>
              </label>
            </div>
          </div>

          <button
            type="button"
            className="mini-btn"
            style={{ alignSelf: 'flex-start' }}
            onClick={() => setShowCustomFields(v => !v)}
          >
            <ChevronDown size={13} style={{ transform: showCustomFields ? 'rotate(180deg)' : 'none' }} />
            {showCustomFields ? '收起仓库 / Model ID / HF Token 设置' : '展开仓库 / Model ID / HF Token 设置'}
          </button>

          {(showCustomFields || form.preset_id === 'custom') && (
            <div className="stack" style={{ gap: '10px' }}>
              <Field label="Hugging Face 仓库（repo_id）">
                <input type="text" value={form.repo_id} disabled={active} onChange={e => updateField('repo_id', e.target.value)} />
              </Field>
              <Field label="GGUF 主权重文件名">
                <input type="text" value={form.filename} disabled={active} onChange={e => updateField('filename', e.target.value)} />
              </Field>
              <div className="grid-two">
                <Field label="视觉权重文件（mmproj，可选）">
                  <input type="text" value={form.mmproj_filename || ''} disabled={active} onChange={e => updateField('mmproj_filename', e.target.value)} />
                </Field>
                <Field label="对外暴露的 Model ID（alias）">
                  <input type="text" value={form.model_alias} disabled={active} onChange={e => updateField('model_alias', e.target.value)} />
                </Field>
              </div>
              <Field label="Hugging Face Token（可选，仅私有或限速仓库需要）">
                <input
                  type="password"
                  placeholder={llmRuntime?.config?.has_hf_token ? '已保存（留空保持不变）' : 'hf_...（公开模型无需填写）'}
                  value={form.hf_token}
                  disabled={active}
                  onChange={e => updateField('hf_token', e.target.value)}
                />
              </Field>
            </div>
          )}
        </Section>
      </div>

      {/* Right Column: OpenAI API Info, Streaming Chat Playground, Progress & Logs */}
      <div className="stack">
        <Section
          title="OpenAI 兼容 API 接入"
          action={openSettings && (
            <Button className="mini-btn" onClick={openSettings}>
              <KeyRound size={13} />
              管理 API Key
            </Button>
          )}
        >
          <div className="llm-api-box">
            <div className="row between wrap" style={{ gap: '8px' }}>
              <div>
                <small className="muted">大模型专用 Base URL（推荐）</small>
                <div className="mono small">{snippets.baseUrl}</div>
              </div>
              <Button className="mini-btn" onClick={() => copyText('base', snippets.baseUrl)}>
                {copiedKey === 'base' ? <Check size={13} /> : <Copy size={13} />}
                复制地址
              </Button>
            </div>

            <div className="row between wrap" style={{ gap: '8px' }}>
              <div>
                <small className="muted">统一 Base URL（与生图共用 ds-... 密钥）</small>
                <div className="mono small">{unifiedSnippets.baseUrl}</div>
              </div>
              <Button className="mini-btn" onClick={() => copyText('unified', unifiedSnippets.baseUrl)}>
                {copiedKey === 'unified' ? <Check size={13} /> : <Copy size={13} />}
                复制地址
              </Button>
            </div>

            <div className="row between wrap" style={{ gap: '8px' }}>
              <div>
                <small className="muted">Model ID</small>
                <div className="mono small">{activeModelAlias}</div>
              </div>
              <Button className="mini-btn" onClick={() => copyText('model', activeModelAlias)}>
                {copiedKey === 'model' ? <Check size={13} /> : <Copy size={13} />}
                复制模型名
              </Button>
            </div>
          </div>

          <div className="row between wrap" style={{ gap: '8px' }}>
            <div className="tabs" style={{ marginBottom: 0 }}>
              <button type="button" className={snippetTab === 'curl' ? 'active' : ''} onClick={() => setSnippetTab('curl')}>cURL</button>
              <button type="button" className={snippetTab === 'python' ? 'active' : ''} onClick={() => setSnippetTab('python')}>Python (openai)</button>
            </div>
            <Button
              className="mini-btn"
              onClick={() => copyText('code', snippetTab === 'curl' ? snippets.curl : snippets.python)}
            >
              {copiedKey === 'code' ? <Check size={13} /> : <Copy size={13} />}
              复制代码
            </Button>
          </div>
          <pre className="llm-code-pre">{snippetTab === 'curl' ? snippets.curl : snippets.python}</pre>
        </Section>

        <Section
          title="在线流式对话测试"
          action={messages.length > 0 && (
            <Button className="mini-btn" onClick={() => { setMessages([]); setChatStats(null); setChatError(''); }} disabled={streaming}>
              <Trash2 size={13} />
              清空对话
            </Button>
          )}
        >
          {!ready && !IS_DEMO && (
            <p className="muted small">当前大模型尚未就绪，请先在左侧点击「启动 {form.gpu || 'L4'} 大模型服务」，就绪后即可直接对话调试。</p>
          )}

          <div className="grid-two">
            <Field label="Temperature">
              <input
                type="number"
                min={0}
                max={2}
                step={0.1}
                value={temperature}
                onChange={e => setTemperature(Number(e.target.value))}
                disabled={streaming}
              />
            </Field>
            <Field label="Max Tokens">
              <input
                type="number"
                min={64}
                max={32768}
                step={128}
                value={maxTokens}
                onChange={e => setMaxTokens(Number(e.target.value))}
                disabled={streaming}
              />
            </Field>
          </div>

          <Field label="System Prompt">
            <input
              type="text"
              value={systemPrompt}
              onChange={e => setSystemPrompt(e.target.value)}
              disabled={streaming}
            />
          </Field>

          <div className="llm-chat-box">
            <div className="llm-chat-messages">
              {messages.length === 0 ? (
                <div className="muted small" style={{ textAlign: 'center', padding: '24px 8px' }}>
                  发送第一条消息，实时测试 {activeModelAlias} 流式输出
                </div>
              ) : (
                messages.map((m, idx) => {
                  if (m.role === 'user') {
                    return (
                      <div key={idx} className="llm-msg user">
                        <div className="llm-msg-role">渡鸦</div>
                        <div className="llm-msg-body">{m.content}</div>
                      </div>
                    );
                  }
                  const parsed = splitThinkContent(m.content);
                  return (
                    <div key={idx} className="llm-msg assistant">
                      <div className="llm-msg-role">{activeModelAlias}</div>
                      {parsed.think && (
                        <details className="llm-think-block" open={parsed.thinkingInProgress}>
                          <summary>{parsed.thinkingInProgress ? '思考中…' : '展开思考过程'}</summary>
                          <div className="llm-think-body">{parsed.think}</div>
                        </details>
                      )}
                      <div className="llm-msg-body">{parsed.answer || (m.pending ? '生成中…' : '')}</div>
                    </div>
                  );
                })
              )}
              <div ref={chatBottomRef} />
            </div>

            <ErrorBox error={chatError} />
            {chatStats && (
              <div className="muted small">
                本轮耗时 {chatStats.elapsedSec}s · 约 {chatStats.speed} chunk/s
              </div>
            )}

            <form className="row" style={{ gap: '8px', alignItems: 'flex-end' }} onSubmit={sendChat}>
              <textarea
                rows={2}
                placeholder={ready || IS_DEMO ? '输入测试提示词，Enter 发送，Shift+Enter 换行…' : '等待模型启动就绪…'}
                value={chatInput}
                disabled={(!ready && !IS_DEMO) || streaming}
                onChange={e => setChatInput(e.target.value)}
                onKeyDown={e => {
                  if (e.key === 'Enter' && !e.shiftKey) {
                    e.preventDefault();
                    sendChat();
                  }
                }}
                style={{ flex: 1, minHeight: '46px' }}
              />
              {streaming ? (
                <Button onClick={() => abortRef.current?.abort()}>
                  <Square size={15} />
                  停止
                </Button>
              ) : (
                <Button primary type="submit" disabled={(!ready && !IS_DEMO) || !chatInput.trim()}>
                  <Send size={15} />
                  发送
                </Button>
              )}
            </form>
          </div>
        </Section>

        <Fold title={ready ? '启动进度 · 已完成' : '启动进度'} memory="llm-startup-steps" open={!ready}>
          <ol className="startup-steps">
            {steps.map((s, i) => (
              <li key={s} className={i <= at ? 'done' : ''}>
                <span>{i < at || ready ? <Check size={14} /> : i + 1}</span>
                <div>
                  <strong>{s}</strong>
                  <small>{i < at || ready ? '已完成' : i === at ? '正在进行' : '等待中'}</small>
                </div>
              </li>
            ))}
          </ol>
        </Fold>

        <Fold title="运行日志与 llama-server 输出" memory="llm-logs">
          <Button
            onClick={async () => {
              try {
                const res = await api('/api/llm/runtime/logs');
                setLogs(res.logs || []);
                setServerLog(res.server_log || '');
                setError('');
              } catch (e) {
                setError(e.message);
              }
            }}
          >
            <Terminal size={16} />
            刷新日志
          </Button>
          <div className="logs">
            {(logs || llmRuntime?.logs || []).length ? (
              (logs || llmRuntime.logs).map((l, i) => (
                <div key={i}>
                  {`${l.time ? new Date(Number(l.time) * 1000).toLocaleTimeString('zh-CN') + ' · ' : ''}${l.message || JSON.stringify(l)}`}
                </div>
              ))
            ) : (
              <p>暂无运行日志。</p>
            )}
          </div>
          {serverLog && (
            <pre className="llm-code-pre" style={{ maxHeight: '220px' }}>{serverLog}</pre>
          )}
        </Fold>

        <Fold title="分账历史记录（大模型 vs 生图）" memory="llm-cu-history">
          <div className="row between wrap" style={{ gap: '8px' }}>
            <small className="muted">
              合并累计：大模型 {Number(llmTotalCu || 0).toFixed(2)} CU · 生图 {Number(imgTotalCu || 0).toFixed(2)} CU
            </small>
            <Button className="mini-btn" onClick={resetCuTotals}>
              重置累计统计
            </Button>
          </div>
          {combinedHistory.length === 0 ? (
            <p className="muted small">暂无已结束的历史计费记录。</p>
          ) : (
            <div className="stack" style={{ gap: '8px' }}>
              {combinedHistory.slice(0, 15).map((item, idx) => (
                <div key={item.session_id || idx} className="cu-history-row">
                  <div className="row between wrap" style={{ gap: '6px' }}>
                    <strong>
                      [{item.scopeLabel}] {item.gpu || 'GPU'}{item.model ? ` · ${item.model}` : ''}
                    </strong>
                    <strong>{formatCu(item.cu_used)}</strong>
                  </div>
                  <div className="muted small">
                    时长 {formatUptime(item.uptime_seconds)} · 费率 {Number(item.rate_hourly || 0).toFixed(2)} CU/h · 原因 {item.reason || 'stopped'}
                  </div>
                </div>
              ))}
            </div>
          )}
        </Fold>
      </div>
    </div>
  );
}
