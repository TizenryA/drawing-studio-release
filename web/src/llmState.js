export const LLM_GPU_VRAM_GB = {
  G4: 96,
  H100: 80,
  A100_80GB: 80,
  A100: 40,
  L4: 24,
  V100: 16,
  T4: 16,
};

export function getLlmViewState(llmRuntime, llmError) {
  const uncertain = !llmRuntime || !!llmError;
  const state = llmRuntime?.state;
  const hasRuntimeId = Boolean(llmRuntime?.runtime_id || llmRuntime?.endpoint);
  const isUnknown = state === 'allocation_unknown';
  const isDisconnected = state === 'disconnected';
  const isWaitingCapacity = state === 'waiting_for_capacity';
  const active = [
    'allocation_unknown',
    'stopping',
    'allocating',
    'waiting_for_capacity',
    'bootstrapping',
    'downloading_binary',
    'downloading_model',
    'starting_llm',
    'ready',
  ].includes(state);
  const ready = state === 'ready';
  const canStart = !uncertain && !hasRuntimeId && ['off', 'error'].includes(state);
  const needsReset = !uncertain && (isUnknown || isDisconnected || (state === 'error' && hasRuntimeId));

  let statusSubtitle;
  if (ready) {
    statusSubtitle = `OpenAI 兼容接口在线（${llmRuntime?.model_alias || llmRuntime?.config?.model_alias || 'Qwen3.8-27B'}）`;
  } else if (uncertain) {
    statusSubtitle = '正在获取大模型机器状态，请稍候…';
  } else if (isDisconnected) {
    statusSubtitle = llmRuntime?.error || 'Colab LLM 运行时连接已中断，请安全复位后重新开机';
  } else if (isWaitingCapacity) {
    statusSubtitle = llmRuntime?.message || '暂无空闲算力，正在自动排队抢卡…';
  } else if (state === 'downloading_binary') {
    statusSubtitle = llmRuntime?.message || '正在下载并校验 CUDA 版 llama-server…';
  } else if (state === 'downloading_model') {
    statusSubtitle = llmRuntime?.message || '正在从 Hugging Face 拉取 GGUF 权重…';
  } else if (state === 'starting_llm') {
    statusSubtitle = llmRuntime?.message || '正在加载模型至显存并启动 OpenAI 服务…';
  } else {
    statusSubtitle = llmRuntime?.message || '在独立的 Colab L4 上按需部署无审核 Qwen3.8 OpenAI 服务';
  }

  const showMemory = !uncertain && !isDisconnected && !isWaitingCapacity && state !== 'off' && llmRuntime?.memory_used != null;
  const memoryPercent = showMemory && llmRuntime?.memory_total
    ? Math.min(100, (100 * llmRuntime.memory_used) / llmRuntime.memory_total)
    : 0;

  return {
    uncertain,
    state,
    hasRuntimeId,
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
  };
}

export function estimateLlmVramGb({
  modelSizeGb = 16.2,
  mmprojGb = 0.87,
  enableVision = false,
  ctxSize = 32768,
  kvCacheType = 'q8_0',
}) {
  const weights = Math.max(0, Number(modelSizeGb) || 0) + (enableVision ? Math.max(0, Number(mmprojGb) || 0) : 0);
  const ctxK = Math.max(1, (Number(ctxSize) || 32768) / 1024);
  const kvPer1k = kvCacheType === 'f16' ? 0.14 : kvCacheType === 'q4_0' ? 0.045 : 0.08;
  const overhead = 1.2;
  return Number((weights + overhead + ctxK * kvPer1k).toFixed(1));
}

export function getLlmVramWarning({
  gpu = 'L4',
  modelSizeGb = 16.2,
  mmprojGb = 0.87,
  enableVision = false,
  ctxSize = 32768,
  kvCacheType = 'q8_0',
}) {
  const gpuKey = String(gpu || 'L4').toUpperCase();
  const gpuVramGb = LLM_GPU_VRAM_GB[gpuKey] || 0;
  const estimatedGb = estimateLlmVramGb({ modelSizeGb, mmprojGb, enableVision, ctxSize, kvCacheType });
  if (!gpuVramGb) {
    return { level: 'ok', estimatedGb, gpuVramGb: 0, message: `预估显存占用约 ${estimatedGb} GB` };
  }
  if (estimatedGb > gpuVramGb - 0.5) {
    return {
      level: 'danger',
      estimatedGb,
      gpuVramGb,
      message: `预估显存 ${estimatedGb} GB 接近或超出 ${gpuKey}（${gpuVramGb} GB）上限，建议减小上下文、开启 Q8/Q4 KV 缓存或改用 A100/G4`,
    };
  }
  if (estimatedGb > gpuVramGb - 2.2) {
    return {
      level: 'warn',
      estimatedGb,
      gpuVramGb,
      message: `预估显存 ${estimatedGb} / ${gpuVramGb} GB（余量较紧），建议保持 Q8_0 KV 缓存或适当降低 ctx_size`,
    };
  }
  return {
    level: 'ok',
    estimatedGb,
    gpuVramGb,
    message: `预估显存 ${estimatedGb} / ${gpuVramGb} GB（${gpuKey} 余量充足）`,
  };
}

export function buildOpenAiSnippets({ origin = 'https://drawing.tizenty.xyz', basePath = '/api/llm/v1', modelAlias = 'qwen3.8-27b-uncensored' }) {
  const cleanOrigin = String(origin || '').replace(/\/+$/, '');
  const cleanPath = String(basePath || '/api/llm/v1');
  const baseUrl = `${cleanOrigin}${cleanPath.startsWith('/') ? '' : '/'}${cleanPath}`;
  const curl = [
    `curl -sS ${baseUrl}/chat/completions \\`,
    `  -H "Authorization: Bearer $DRAW_API_KEY" \\`,
    `  -H "Content-Type: application/json" \\`,
    `  -d '{`,
    `    "model": "${modelAlias}",`,
    `    "messages": [{"role": "user", "content": "你好，介绍一下你自己"}],`,
    `    "stream": true`,
    `  }'`,
  ].join('\n');

  const python = [
    `from openai import OpenAI`,
    ``,
    `client = OpenAI(`,
    `    base_url="${baseUrl}",`,
    `    api_key="ds-你的API密钥",`,
    `)`,
    ``,
    `resp = client.chat.completions.create(`,
    `    model="${modelAlias}",`,
    `    messages=[{"role": "user", "content": "你好"}],`,
    `    stream=True,`,
    `)`,
    `for chunk in resp:`,
    `    delta = chunk.choices[0].delta.content or ""`,
    `    print(delta, end="", flush=True)`,
  ].join('\n');

  return { baseUrl, curl, python };
}

export function splitThinkContent(rawText) {
  const text = String(rawText || '');
  const openTag = '<think>';
  const closeTag = '</think>';
  const start = text.indexOf(openTag);
  if (start === -1) {
    return { think: '', answer: text, thinkingInProgress: false };
  }
  const before = text.slice(0, start);
  const rest = text.slice(start + openTag.length);
  const end = rest.indexOf(closeTag);
  if (end === -1) {
    return { think: rest.trim(), answer: before.trimStart(), thinkingInProgress: true };
  }
  const think = rest.slice(0, end).trim();
  const after = (before + rest.slice(end + closeTag.length)).trimStart();
  return { think, answer: after, thinkingInProgress: false };
}
