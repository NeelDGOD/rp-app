// Every model source the app knows. `presets` are one-tap model ids for the model list.
export const ALL_PROVIDERS = {
  // Hugging Face is disabled: free accounts no longer get Inference Providers credits.
  // huggingface: {
  //   label: "Hugging Face",
  //   tokenKey: "hf_token", modelKey: "hf_model", defaultModel: "deepseek-ai/DeepSeek-V3",
  //   tokenLabel: "Hugging Face Token", tokenPlaceholder: "hf_…",
  //   modelHint: "Full model string", modelExample: "deepseek-ai/DeepSeek-V4-Pro:novita",
  // },
  openrouter: {
    label: "OpenRouter",
    tokenKey: "openrouter_token", modelKey: "openrouter_model", defaultModel: "",
    tokenLabel: "OpenRouter API Key", tokenPlaceholder: "sk-or-…",
    modelHint: "Full model slug", modelExample: "anthropic/claude-sonnet-5",
    presets: [
      { label: "Nemotron Ultra (free)", model: "nvidia/nemotron-3-ultra-550b-a55b:free" },
      { label: "Nemotron Super (free)", model: "nvidia/nemotron-3-super-120b-a12b:free" },
    ],
  },
  nvidia: {
    label: "NVIDIA",
    tokenKey: "nvidia_token", modelKey: "nvidia_model", defaultModel: "deepseek-ai/deepseek-v4.1-flash",
    tokenLabel: "NVIDIA API Key", tokenPlaceholder: "nvapi-…",
    modelHint: "Model id from build.nvidia.com", modelExample: "deepseek-ai/deepseek-v4.1-flash",
    presets: [
      { label: "DeepSeek 4.1 Flash", model: "deepseek-ai/deepseek-v4.1-flash" },
      { label: "Kimi K3", model: "moonshotai/kimi-k3" },
    ],
  },
  gemini: {
    label: "Gemini",
    tokenKey: "gemini_token", modelKey: "gemini_model", defaultModel: "gemini-3.8-flash",
    tokenLabel: "Google AI Studio API Key", tokenPlaceholder: "AIza…",
    modelHint: "Gemini model id", modelExample: "gemini-3.8-flash",
    presets: [{ label: "Gemini 3.8 Flash", model: "gemini-3.8-flash" }],
  },
  mistral: {
    label: "Mistral",
    tokenKey: "mistral_token", modelKey: "mistral_model", defaultModel: "mistral-large-latest",
    tokenLabel: "Mistral API Key", tokenPlaceholder: "Mistral API key",
    modelHint: "Mistral model id", modelExample: "mistral-large-latest",
    presets: [
      { label: "Mistral Large", model: "mistral-large-latest" },
      { label: "Mistral Small", model: "mistral-small-latest" },
    ],
  },
  groq: {
    label: "Groq",
    tokenKey: "groq_token", modelKey: "groq_model", defaultModel: "llama-3.3-70b-versatile",
    tokenLabel: "Groq API Key", tokenPlaceholder: "gsk_…",
    modelHint: "Groq model id", modelExample: "llama-3.3-70b-versatile",
    presets: [
      { label: "Llama 3.3 70B", model: "llama-3.3-70b-versatile" },
      { label: "GPT-OSS 120B", model: "openai/gpt-oss-120b" },
    ],
  },
  navy: {
    label: "NavyAI",
    tokenKey: "navy_token", modelKey: "navy_model", defaultModel: "",
    tokenLabel: "NavyAI API Key", tokenPlaceholder: "sk-navy-…",
    modelHint: "Model id from NavyAI's model list", modelExample: "model-id-from-api.navy",
    presets: [],
  },
  puter: {
    label: "Puter",
    tokenKey: "puter_token", modelKey: "puter_model", defaultModel: "deepseek/deepseek-v4.1-flash:free",
    tokenLabel: "Puter Auth Token", tokenPlaceholder: "Puter auth token",
    modelHint: "Model id; the ones ending in :free cost nothing", modelExample: "deepseek/deepseek-v4.1-flash:free",
    presets: [
      { label: "DeepSeek 4.1 Flash (free)", model: "deepseek/deepseek-v4.1-flash:free" },
      { label: "DeepSeek V4 Flash (free)", model: "deepseek/deepseek-v4-flash:free" },
      { label: "DeepSeek V3.2 (paid)", model: "openrouter:deepseek/deepseek-v3.2" },
      { label: "DeepSeek 4.1 Flash (fast, paid)", model: "deepseek:deepseek/deepseek-flash" },
      { label: "Nemotron Ultra (free)", model: "nvidia/nemotron-3-ultra-550b-a55b:free" },
      { label: "Nemotron Super (free)", model: "nvidia/nemotron-3-super-120b-a12b:free" },
      { label: "Qwen 3.8 Flash (free)", model: "qwen/qwen3.8-flash:free" },
    ],
  },
  budsai: {
    label: "BudsAI",
    // Its bot protection blocks this app's server, so the browser calls it directly (see browserModels.js).
    browserBase: process.env.REACT_APP_BUDSAI_BASE || "https://apichat.budsin.dev/v1",
    // It answers a second request made while one is running with 429, and each reply takes 30 to 60 seconds.
    browserConcurrency: 1,
    tokenKey: "budsai_token", modelKey: "budsai_model", defaultModel: "nemotron-3-ultra-550b-a55b",
    tokenLabel: "BudsAI API Key", tokenPlaceholder: "sk-…",
    modelHint: "Most names here are the same Claude model underneath. The ones that answer as themselves are Nemotron, GLM and MiMo. Avoid ids priced at $6 or more per 1M tokens",
    modelExample: "nemotron-3-ultra-550b-a55b",
    presets: [
      {
        label: "Nemotron 3 Ultra (free id, then paid id)",
        name: "Nemotron 3 Ultra",
        group: [
          { model: "nemotron-3-ultra-550b-a55b", retries: 0 },
          { model: "nvidia/nemotron-3-ultra-550b-a55b", retries: 3 },
        ],
      },
      { label: "GLM 5.3 Flash", model: "glm-5-3-flash" },
      { label: "GLM 5.3", model: "glm-5-3" },
    ],
  },
  forest: {
    label: "Forest Proxy",
    tokenKey: "forest_token", modelKey: "forest_model", defaultModel: "muse/glm-5.3-flash-free",
    tokenLabel: "Forest Proxy API Key", tokenPlaceholder: "sk-…",
    modelHint: "Model id from the proxy's dashboard; small quota, and some ids are often down", modelExample: "muse/glm-5.3-flash-free",
    presets: [
      { label: "GLM 5.3 Flash (free)", model: "muse/glm-5.3-flash-free" },
      { label: "DeepSeek V4 Flash", model: "china/DeepSeek-V4-Flash" },
      { label: "DeepSeek V4 Pro", model: "china/DeepSeek-V4-Pro" },
    ],
  },
  routmy: {
    label: "rout.my",
    tokenKey: "routmy_token", modelKey: "routmy_model", defaultModel: "deepseek/deepseek-v4-flash",
    tokenLabel: "rout.my API Key", tokenPlaceholder: "sk_…",
    modelHint: "Exact id from api.rout.my/v1/models. Free plan: 650,000 quota a day, 10 requests a minute; each model spends its multiplier times the tokens",
    modelExample: "deepseek/deepseek-v4-flash",
    presets: [
      { label: "DeepSeek V4 Flash (0.5x)", model: "deepseek/deepseek-v4-flash" },
      { label: "DeepSeek V4.1 Flash (0.8x)", model: "deepseek/deepseek-v4.1-flash" },
      { label: "GLM 5.3 Flash (0.7x)", model: "z-ai/glm-5.3-flash" },
    ],
  },
  hms: {
    label: "100milionseek",
    tokenKey: "hms_token", modelKey: "hms_model", defaultModel: "deepseek-v4.1-flash-free",
    tokenLabel: "100milionseek API Key", tokenPlaceholder: "hms-…",
    modelHint: "One model, free: 100 million tokens a day per account, 5 requests at once. It adds its own hidden instructions of about 600 tokens to every request",
    modelExample: "deepseek-v4.1-flash-free",
    presets: [{ label: "DeepSeek V4.1 Flash (free)", model: "deepseek-v4.1-flash-free" }],
  },
  numes: {
    label: "Numes",
    tokenKey: "numes_token", modelKey: "numes_model", defaultModel: "deepseek/deepseek-v4.1-flash:free",
    tokenLabel: "Numes API Key", tokenPlaceholder: "sk-numes-v1-…",
    modelHint: "Model id from numes.ai/dashboard/models; the ones ending in :free cost nothing. The free ones are often at capacity, so it is best placed late in the list",
    modelExample: "deepseek/deepseek-v4.1-flash:free",
    presets: [
      { label: "DeepSeek 4.1 Flash (free)", model: "deepseek/deepseek-v4.1-flash:free" },
      { label: "Amazon Ergo 1.0 (free)", model: "amazon/ergo-1.0:free" },
    ],
  },
  freetheai: {
    label: "FreeTheAI",
    tokenKey: "freetheai_token", modelKey: "freetheai_model", defaultModel: "fta/ocz/deepseek-v4.1-flash-free",
    tokenLabel: "FreeTheAI API Key", tokenPlaceholder: "ftai_…",
    modelHint: "Model id from freetheai.org; free ones end in -free or :free. Free models need the daily check-in on their site", modelExample: "fta/ocz/deepseek-v4.1-flash-free",
    presets: [
      { label: "DeepSeek 4.1 Flash (free)", model: "fta/ocz/deepseek-v4.1-flash-free" },
      { label: "DeepSeek Chat", model: "fta/zzz/deepseek-chat" },
      { label: "DeepSeek V4 Flash 0731", model: "fta/cat/deepseek-ai/deepseek-v4-flash-0731" },
      { label: "GLM 5.3 Flash (free)", model: "fta/ocz/glm-5.3-flash-free" },
      { label: "Nemotron Ultra (free)", model: "fta/kai/nvidia/nemotron-3-ultra-550b-a55b:free" },
    ],
  },
};

// Sources switched off for now. They disappear from the app, but their saved keys and model-list entries are
// kept and still synced, so removing a name from this list brings them back exactly as they were.
const DISABLED = ["navy", "nvidia", "mistral", "groq", "openrouter", "gemini", "puter", "forest", "freetheai"];

export const PROVIDERS = Object.fromEntries(Object.entries(ALL_PROVIDERS).filter(([id]) => !DISABLED.includes(id)));

export const DEFAULT_PROVIDER = "budsai";
