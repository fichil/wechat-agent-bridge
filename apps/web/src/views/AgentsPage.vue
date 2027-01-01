<script setup lang="ts">
import { ref, computed, onMounted, onBeforeUnmount, watch } from "vue";
import { ElMessageBox } from "element-plus";
import {
  api,
  type AgentList,
  type PluginAction,
  type ApiProfile,
  type ProfileCreate,
  type ProfileTask,
} from "../api";
import ApiProfilesPanel from "../components/ApiProfilesPanel.vue";
import { useAiConfigStore } from "../stores/ai-config";
import { useUnsavedChanges } from "../unsaved-changes";
const labels = {
  text: "文字生成",
  image: "图片读取",
  video: "视频画面",
  asr: "语音识别",
  tts: "语音合成",
};
type Cap = keyof typeof labels;
const caps = Object.keys(labels) as Cap[];

const config = useAiConfigStore();
const draft = ref<AgentList>(),
  original = ref(""),
  active = ref(""),
  search = ref(""),
  busy = ref(false);
const issue = ref(""),
  notice = ref(""),
  asr = ref(""),
  avatar = ref(""),
  token = ref(""),
  login = ref("未检测");
const plugin = ref<Awaited<ReturnType<typeof api.plugin>>>();
const service = ref<Awaited<ReturnType<typeof api.voiceService>>>();
const workspace = ref(""),
  ttsKey = ref(""),
  verifyVoice = ref(false);
const voiceDirty = computed(
  () =>
    active.value === "bailian" &&
    (!!ttsKey.value ||
      workspace.value !== (service.value?.workspace_id || "") ||
      verifyVoice.value),
);
const current = computed(() => draft.value?.agents[active.value]);
const profiles = computed(() =>
  Object.fromEntries(config.items.map((p) => [p.profile_id, p])),
);
const selected = ref<ApiProfile>();
const fields = ref<ProfileCreate>(),
  initialFields = ref(""),
  beforeOpen = ref("");
const pending = ref<ProfileTask>(),
  previewing = ref(false);
const locked = computed(() => busy.value || !!pending.value);
const dirty = computed(
  () =>
    !!draft.value &&
    (JSON.stringify(draft.value) !== original.value ||
      !!asr.value ||
      voiceDirty.value ||
      !!token.value ||
      !!avatar.value ||
      (!!fields.value && JSON.stringify(fields.value) !== initialFields.value)),
);
const visible = computed(() =>
  Object.keys(draft.value?.agents || {}).filter(
    (id) =>
      id !== "$new" &&
      [
        draft.value?.names[id],
        profiles.value?.provider,
        profiles.value?.model,
        subtitle(id),
      ]
        .join(" ")
        .toLowerCase()
        .includes(search.value.trim().toLowerCase()),
  ),
);
const builtins: Record<string, string> = {
  "codex-cli": "本机登录",
  vidu: "本机插件",
  bailian: "独立语音服务",
};
function subtitle(id: string) {
  const p = profiles.value[id];
  return p ? p.provider + " · " + p.model : builtins[id] || "API";
}
function accept(data: AgentList) {
  draft.value = data;
  original.value = JSON.stringify(data);
  active.value = "";
  fields.value = undefined;
  selected.value = undefined;
  asr.value = avatar.value = token.value = ttsKey.value = "";
  verifyVoice.value = false;
}
async function refresh() {
  if (
    locked.value ||
    (dirty.value && !window.confirm("重新读取将丢弃修改，确认继续？"))
  )
    return;
  issue.value = notice.value = "";
  busy.value = true;
  try {
    const [d] = await Promise.all([api.agents(), config.load()]);
    accept(d);
  } catch (e) {
    issue.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
function makeFields(p?: ApiProfile): ProfileCreate {
  return {
    name: p?.name || "",
    model: p?.model || "",
    provider: p?.provider || "openai",
    protocol: p?.protocol || "openai_responses",
    base_url: p?.base_url || "https://api.openai.com/v1",
    api_key: "",
    anthropic_version: p?.anthropic_version || "2026-10-21",
    workspace_id: p?.workspace_id || "",
    speech_protocol: p?.speech_protocol || "auto",
    speech_model: p?.speech_model || "",
    preview_only: false,
  };
}
async function open(id: string) {
  const d = draft.value;
  if (!d || locked.value || active.value) return;
  issue.value = notice.value = "";
  beforeOpen.value = JSON.stringify(d);
  if (id === "$new") {
    d.agents[id] = { enabled: false, capabilities: ["text"] };
    d.names[id] = "新 Agent";
    d.supported[id] = [...caps];
  } else if (id === "bailian") {
    busy.value = true;
    try {
      service.value = await api.voiceService();
      workspace.value = service.value.workspace_id;
    } catch (e) {
      issue.value = (e as Error).message;
      return;
    } finally {
      busy.value = false;
    }
  }
  if (!builtins[id]) {
    selected.value = profiles.value[id];
    if (!selected.value && id !== "$new") {
      issue.value = "连接列表已变化，请重新读取。";
      return;
    }
    fields.value = makeFields(selected.value);
    initialFields.value = JSON.stringify(fields.value);
  }
  active.value = id;
}
async function testConnection(id: string) {
  if (
    window.confirm(
      "向 " + title(id) + " 发送合成测试请求，可能产生费用。确认测试？",
    )
  ) {
    await open(id);
    if (fields.value && active.value === id) await save(true);
  }
}
function cancel() {
  if (locked.value) return;
  if (
    ((active.value !== "$new" &&
      JSON.stringify(draft.value) !== beforeOpen.value) ||
      (fields.value && JSON.stringify(fields.value) !== initialFields.value) ||
      asr.value ||
      token.value ||
      voiceDirty.value) &&
    !window.confirm("放弃本次配置修改？")
  )
    return;
  const old = original.value;
  accept(JSON.parse(beforeOpen.value));
  original.value = old;
  issue.value = notice.value = "";
}
const available = computed(() =>
  fields.value
    ? caps.filter(
        (c) => c !== "asr" || fields.value?.protocol.startsWith("openai_"),
      )
    : draft.value?.supported[active.value] || [],
);
watch(
  () => fields.value?.protocol,
  () => {
    if (
      fields.value &&
      current.value?.capabilities.includes("asr") &&
      !available.value.includes("asr")
    )
      toggle("asr");
  },
);
function rank(k: Cap, index: number) {
  const d = draft.value!,
    id = active.value,
    a = d.agents[id]!;
  const list = d.routes[k]!.filter((p) => p !== id);
  if (index >= 0) {
    if (!a.capabilities.includes(k)) a.capabilities.push(k);
    a.enabled = true;
    list.splice(index, 0, id);
  }
  d.routes[k] = list;
}
function title(id: string) {
  return (
    (id === active.value && fields.value?.name) || draft.value?.names[id] || id
  );
}
function positions(k: Cap) {
  return draft.value!.routes[k]!.filter((p) => p !== active.value).length + 1;
}
function toggle(cap: Cap) {
  const item = current.value;
  if (!item || !draft.value) return;
  if (item.capabilities.includes(cap)) {
    item.capabilities = item.capabilities.filter((c) => c !== cap);
    draft.value.routes[cap] = draft.value.routes[cap]!.filter(
      (id) => id !== active.value,
    );
  } else item.capabilities.push(cap);
}
function eligible(k: Cap) {
  const d = draft.value!;
  return Object.keys(d.agents).filter(
    (id) =>
      d.agents[id]!.capabilities.includes(k) && !d.routes[k]?.includes(id),
  );
}
function add(k: Cap, event: Event) {
  const el = event.target as HTMLSelectElement;
  if (eligible(k).includes(el.value)) {
    draft.value!.routes[k]!.push(el.value);
    notice.value = "";
  }
  el.value = "";
}
function move(k: Cap, i: number, delta: number) {
  notice.value = "";
  const list = draft.value!.routes[k]!,
    id = list.splice(i, 1)[0];
  if (delta && id) list.splice(i + delta, 0, id);
}

async function finish(task: ProfileTask) {
  pending.value = task;
  while (task.status === "running" || task.status === "queued") {
    await new Promise((resolve) => setTimeout(resolve, 500));
    if (disposed) throw Error("页面已切换");
    task = await api.profileTask(task.task_id);
  }
  pending.value = undefined;
  if (task.status !== "completed")
    throw Error(task.message || "测试未通过，配置未保存。");
  return task;
}
function report(v: ProfileTask["verification"]) {
  return (
    "文本与 JSON 测试通过 · 图片" +
    (v?.vision === "supported" ? "支持" : "未通过") +
    " · 语音合成" +
    (v?.speech?.status === "supported" ? "支持" : "未验证") +
    "。语音识别和视频未单独测试。"
  );
}
function policy() {
  const d = draft.value!;
  return {
    expected_revision: d.revision,
    agents: d.agents,
    routes: d.routes,
    asr_workspace: d.asr_workspace,
    asr_key: asr.value || undefined,
  };
}
async function save(preview = false): Promise<boolean> {
  if (busy.value || !draft.value) return false;
  issue.value = notice.value = "";
  if (current.value?.enabled && !current.value.capabilities.length) {
    issue.value = "请至少选择一种能力";
    return false;
  }
  if (token.value || avatar.value) {
    issue.value = "请先单独保存或清空 Vidu 凭据";
    return false;
  }
  busy.value = true;
  try {
    if (fields.value) {
      if (!pending.value) previewing.value = preview;
      const { api_key, ...f } = fields.value;
      const body = { ...f, policy: policy(), preview_only: previewing.value };
      const p = selected.value;
      const result = await finish(
        pending.value ??
          (p
            ? await api.updateApiProfile({
                ...body,
                profile_id: p.profile_id,
                expected_revision: p.revision,
                ...(api_key ? { api_key } : {}),
              })
            : await api.createApiProfile({ ...body, api_key })),
      );
      if (previewing.value) {
        notice.value = report(result.verification);
        return true;
      }
      // The task committed. A failed refresh must not invite a second billed submission.
      notice.value = "API 配置已保存，所有微信账号共用。";
      fields.value = undefined;
      selected.value = undefined;
      draft.value = undefined;
      active.value = "";
      try {
        accept(await api.agents());
        await config.load();
      } catch {
        issue.value = "配置已保存，列表刷新失败，请重新读取。";
      }
    } else {
      const voice =
        voiceDirty.value && service.value
          ? {
              expected_revision: service.value.revision,
              workspace_id: workspace.value,
              api_key: ttsKey.value || undefined,
            }
          : undefined;
      accept(await api.configureAgents({ ...policy(), voice }));
      notice.value = voice
        ? "百炼语音测试通过，配置已保存"
        : "已应用到全部微信账号";
    }
    return true;
  } catch (e) {
    issue.value = (e as Error).message;
    return false;
  } finally {
    busy.value = false;
  }
}
useUnsavedChanges(dirty, () => save(), locked);
async function remove() {
  const p = selected.value;
  if (!p || locked.value) return;
  const count = profiles.value[p.profile_id]?.usage_count;
  if (count) {
    issue.value = "该服务正被 " + count + " 个会话使用，请先更换首选。";
    return;
  }
  try {
    await ElMessageBox.confirm(
      "删除“" + p.name + "”？未保存修改也将丢弃。",
      "删除 API 配置",
      { confirmButtonText: "删除", cancelButtonText: "取消", type: "warning" },
    );
  } catch {
    return;
  }
  busy.value = true;
  try {
    await api.deleteApiProfile(p.profile_id, p.revision);
    accept(await api.agents());
    await config.load();
    notice.value = "已删除 API 配置";
  } catch (e) {
    issue.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
let disposed = false;
onBeforeUnmount(() => {
  disposed = true;
});
async function vidu(action: PluginAction) {
  if (
    action === "remove" &&
    !window.confirm(
      "卸载 Vidu 将停用本机插件，保留凭据和计费核对记录。确认继续？",
    )
  )
    return;
  busy.value = true;
  issue.value = "";
  try {
    plugin.value = await api.plugin(
      action,
      avatar.value,
      action === "configure" ? token.value : undefined,
    );
    if (action === "configure") {
      avatar.value = token.value = "";
      notice.value = "Vidu 凭据已单独保存";
    }
  } catch (e) {
    issue.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function check() {
  const state: Record<string, string> = {
    missing: "未安装",
    chatgpt: "已登录 ChatGPT",
    api_key: "使用 API 密钥",
    signed_out: "需要登录",
    authenticated: "已登录",
    unavailable: "暂不可用",
  };
  try {
    login.value = state[(await api.cli()).login] || "未知";
  } catch {
    login.value = "检测失败";
  }
}
onMounted(() => {
  void refresh();
  void api
    .plugin("query")
    .then((value) => (plugin.value = value))
    .catch(() => {
      issue.value = "无法读取 Vidu 插件状态";
    });
});
</script>

<template>
  <main class="console-page agent-page">
    <div class="console-heading">
      <div>
        <h1>全局 Agent</h1>
        <p>所有微信账号共用</p>
      </div>
      <div class="console-actions">
        <ElButton :disabled="locked || !!active" @click="refresh"
          >重新读取</ElButton
        >
        <ElButton v-if="dirty && !active" :disabled="locked" @click="save()"
          >保存配置</ElButton
        >
        <ElButton
          type="primary"
          :disabled="locked || !!active || !draft || !config.presets.length"
          @click="open('$new')"
          >＋ 新增 Agent</ElButton
        >
      </div>
    </div>
    <p v-if="!active && (issue || config.error)" role="alert" class="issue">
      {{ issue || config.error }}
    </p>
    <p v-if="!active && notice" role="status" class="save-notice">
      {{ notice }}
    </p>
    <template v-if="draft">
      <section class="surface services">
        <div class="surface-heading">
          <h2>
            服务列表 <small>{{ visible.length }}</small>
          </h2>
          <input
            class="editor-input"
            type="search"
            v-model="search"
            aria-label="搜索 Agent"
            placeholder="搜索名称、服务商或模型"
          />
        </div>
        <div class="service-row service-head">
          <span>Agent / 模型</span><span>已选能力</span><span>状态</span
          ><span>操作</span>
        </div>
        <div class="service-row" v-for="id in visible" :key="id">
          <button
            class="service-name"
            :class="{ 'role-list-item': profiles[id] }"
            @click="open(id)"
            :disabled="locked"
          >
            <span class="service-avatar" :class="id">{{
              id === "codex-cli" ? ">_" : id === "bailian" ? "云" : title(id)[0]
            }}</span>
            <span
              ><strong>{{ draft.names[id] }}</strong
              ><small
                >{{ subtitle(id)
                }}<template v-if="profiles[id]?.usage_count">
                  · {{ profiles[id]?.usage_count }} 个会话使用</template
                ></small
              ></span
            >
          </button>
          <div class="tags">
            <span v-for="cap in draft.agents[id]?.capabilities" :key="cap">{{
              labels[cap]
            }}</span>
          </div>
          <ElSwitch
            v-if="draft.agents[id]"
            v-model="draft.agents[id]!.enabled"
            :aria-label="'启用' + title(id)"
            :disabled="locked || !!active"
            @change="notice = ''"
          />
          <div class="console-actions">
            <button
              class="text-action"
              v-if="profiles[id] || id === 'codex-cli'"
              :disabled="locked"
              @click="id === 'codex-cli' ? check() : testConnection(id)"
            >
              {{ id === "codex-cli" ? "检测登录" : "测试" }}
            </button>
            <button
              class="text-action"
              :disabled="locked"
              :aria-label="'配置 ' + title(id)"
              @click="open(id)"
            >
              配置
            </button>
          </div>
        </div>
        <p v-if="!visible.length">没有匹配的服务</p>
        <p v-if="login !== '未检测'">Codex CLI · {{ login }}</p>
      </section>
      <section class="surface console-detail routes">
        <div class="spread">
          <h2>调用顺序</h2>
          <small>从左到右依次尝试，跳过已停用的服务。</small>
        </div>
        <div v-for="k in caps" :key="k" class="order-line">
          <strong>{{ labels[k] }}</strong>
          <div class="order-list">
            <div
              v-for="(id, i) in draft.routes[k]"
              :key="id"
              class="order-chip"
              :class="{ off: !draft.agents[id]?.enabled }"
            >
              {{ i ? "备用 " + i : "首选" }} · {{ draft.names[id]
              }}{{ draft.agents[id]?.enabled ? "" : "（停用）" }}
              <button
                v-if="i"
                :disabled="busy"
                :aria-label="'前移' + draft.names[id]"
                @click="move(k, i, -1)"
              >
                ↑
              </button>
              <button
                v-if="i + 1 < (draft.routes[k]?.length || 0)"
                :disabled="busy"
                :aria-label="'后移' + draft.names[id]"
                @click="move(k, i, 1)"
              >
                ↓
              </button>
              <button
                :disabled="busy"
                :aria-label="'移除' + labels[k] + draft.names[id]"
                @click="move(k, i, 0)"
              >
                ×
              </button>
            </div>
            <select
              :aria-label="labels[k] + '添加服务'"
              :disabled="busy || !eligible(k).length"
              @change="add(k, $event)"
            >
              <option value="">
                {{ draft.routes[k]?.length ? "＋ 备用" : "选择首选" }}
              </option>
              <option v-for="id in eligible(k)" :key="id" :value="id">
                {{ draft.names[id] }}
              </option>
            </select>
          </div>
        </div>
      </section>
      <div v-if="active && current" class="drawer-shade" @click.self="cancel">
        <form
          class="sheet agent-sheet"
          aria-label="Agent 配置"
          @submit.prevent="save()"
          @keydown.esc.prevent="cancel"
        >
          <header class="spread">
            <h2>
              {{
                active === "$new" ? "新增 Agent" : "配置 " + draft.names[active]
              }}
            </h2>
            <button
              class="text-action"
              type="button"
              :disabled="locked"
              aria-label="关闭"
              @click="cancel"
            >
              ✕
            </button>
          </header>
          <fieldset class="sheet-body" :disabled="locked">
            <template v-if="fields">
              <h3>连接配置</h3>
              <ApiProfilesPanel v-model="fields" :selected="selected" />
              <small v-if="selected?.verification?.tested_at"
                >最近验证 ·
                {{
                  new Date(selected.verification.tested_at).toLocaleString(
                    "zh-CN",
                  )
                }}
                ·
                {{
                  selected.verification.status === "passed"
                    ? "文本通过"
                    : "请重新测试"
                }}<br
              /></small>
              <p
                v-if="
                  selected && profiles[active]?.revision !== selected.revision
                "
                class="issue"
              >
                配置已在其他位置变更，当前草稿保留。
              </p>
              <small
                >保存和测试会发送合成请求，可能产生 API
                费用。更换地址需重新填写密钥。</small
              >
            </template>
            <div v-else-if="active === 'codex-cli'" class="agent-extra">
              <div class="spread">
                <strong>本机登录 · {{ login }}</strong
                ><ElButton native-type="button" :disabled="busy" @click="check"
                  >检测登录</ElButton
                >
              </div>
              <p>
                由运行机器人的 Windows 用户登录 Codex
                CLI。额度来源取决于实际登录方式和订阅适用范围。
              </p>
            </div>
            <div v-else-if="active === 'vidu' && plugin" class="agent-extra">
              <strong
                >{{
                  plugin.installed ? "已安装 " + plugin.installed : "尚未安装"
                }}
                · {{ plugin.configured ? "凭据已保存" : "待配置凭据" }}</strong
              >
              <p
                v-if="plugin.legacy_running || plugin.billing_hold"
                class="issue"
              >
                {{
                  plugin.legacy_running
                    ? "请先停止旧版 Windows 任务。"
                    : "上次计费结果待核对，已暂停调用。"
                }}
              </p>
              <p v-if="plugin.installed">
                {{ plugin.compatible ? "接口兼容" : "需要兼容版本" }}
              </p>
              <p v-if="plugin.available">可用版本 {{ plugin.available }}</p>
              <div class="console-actions">
                <ElButton
                  native-type="button"
                  :disabled="busy"
                  @click="vidu('check')"
                  >检查更新</ElButton
                ><ElButton
                  native-type="button"
                  :disabled="busy"
                  @click="vidu('install')"
                  >{{ plugin.installed ? "更新插件" : "安装插件" }}</ElButton
                ><ElButton
                  native-type="button"
                  v-if="plugin.rollback"
                  :disabled="busy"
                  @click="vidu('rollback')"
                  >回退</ElButton
                ><ElButton
                  native-type="button"
                  v-if="plugin.installed"
                  :disabled="busy"
                  @click="vidu('remove')"
                  >卸载</ElButton
                >
              </div>
              <input
                v-model="avatar"
                class="editor-input"
                placeholder="Vidu 数字人 ID"
              /><input
                v-model="token"
                class="editor-input"
                type="password"
                autocomplete="new-password"
                placeholder="Vidu API Key"
              />
              <ElButton
                native-type="button"
                :disabled="busy || !avatar || !token"
                @click="vidu('configure')"
                >单独保存 Vidu 凭据</ElButton
              >
            </div>

            <div v-else-if="active === 'bailian'" class="agent-extra">
              <h3>
                语音识别 · {{ draft.asr_configured ? "已配置" : "待配置" }}
              </h3>
              <label
                >北京工作空间 ID（可选）<input
                  class="editor-input"
                  v-model="draft.asr_workspace"
                  pattern="[a-zA-Z0-9\-]{0,80}"
              /></label>
              <label
                >识别 API Key<input
                  class="editor-input"
                  v-model="asr"
                  type="password"
                  autocomplete="new-password"
                  placeholder="留空保留"
              /></label>
              <h3>
                语音合成 ·
                {{
                  service?.verification?.status === "supported"
                    ? "已验证"
                    : "待配置"
                }}
              </h3>
              <label
                >百炼工作空间 ID<input
                  class="editor-input"
                  v-model="workspace"
                  :required="voiceDirty"
              /></label>
              <label
                >百炼 API Key<input
                  class="editor-input"
                  v-model="ttsKey"
                  type="password"
                  autocomplete="new-password"
                  placeholder="留空保留"
              /></label>
              <label
                ><input type="checkbox" v-model="verifyVoice" />
                重新测试现有合成配置</label
              >
              <small
                >修改合成配置时会测试并可能计费。识别密钥仅保存，未做识别测试。</small
              >
            </div>
            <div class="spread">
              <h3>能力与调用顺序</h3>
              <ElSwitch
                aria-label="启用服务"
                active-text="启用服务"
                v-model="current.enabled"
                :disabled="locked"
              />
            </div>
            <div class="cap-list">
              <div class="spread" v-for="k in available" :key="k">
                <label
                  ><input
                    type="checkbox"
                    :checked="current.capabilities.includes(k)"
                    @change="toggle(k)"
                  />
                  {{ labels[k] }}</label
                >
                <select
                  :aria-label="labels[k] + '调用位置'"
                  :value="draft.routes[k]!.indexOf(active)"
                  @change="
                    rank(k, Number(($event.target as HTMLSelectElement).value))
                  "
                >
                  <option value="-1">暂不加入</option>
                  <option v-for="n in positions(k)" :key="n" :value="n - 1">
                    {{ n === 1 ? "首选" : "备用 " + (n - 1) }}
                  </option>
                </select>
              </div>
            </div>
            <small>选择位置会启用服务。设为首选后，原首选顺延为备用。</small>
            <div
              class="preview-box"
              v-if="available.some((k) => draft!.routes[k]?.includes(active))"
            >
              <strong>保存后的调用顺序</strong>
              <p
                v-for="k in available.filter((k) =>
                  draft!.routes[k]?.includes(active),
                )"
                :key="k"
              >
                {{ labels[k] }}　{{
                  draft.routes[k]
                    ?.map(
                      (id) =>
                        title(id) +
                        (draft!.agents[id]?.enabled ? "" : "（停用）"),
                    )
                    .join(" → ")
                }}
              </p>
            </div>
            <button
              type="button"
              class="text-action danger"
              v-if="selected"
              @click="remove"
            >
              删除 API 配置
            </button>
          </fieldset>
          <div class="sheet-state" v-if="issue || notice || busy || pending">
            <p v-if="issue" role="alert" class="issue">{{ issue }}</p>
            <p v-if="notice" class="save-notice" role="status">{{ notice }}</p>
            <p v-if="busy" role="status">正在处理，请稍候…</p>
            <ElButton v-if="pending && !busy" @click="save(previewing)"
              >继续查询测试结果</ElButton
            >
          </div>
          <footer class="console-actions">
            <ElButton v-if="fields" :disabled="locked" @click="save(true)"
              >测试连接</ElButton
            >
            <ElButton :disabled="locked" @click="cancel">取消</ElButton>
            <ElButton type="primary" native-type="submit" :disabled="locked">{{
              fields
                ? selected
                  ? "测试并保存"
                  : "测试并新增"
                : voiceDirty
                  ? "测试并保存"
                  : "保存配置"
            }}</ElButton>
          </footer>
        </form>
      </div>
    </template>
  </main>
</template>
