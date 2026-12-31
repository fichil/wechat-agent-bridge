<script setup lang="ts">
import { ref, computed, onMounted } from "vue";
import { api, type AgentList, type PluginAction } from "../api";
import ApiProfilesPanel from "../components/ApiProfilesPanel.vue";
import BailianVoiceSettings from "../components/BailianVoiceSettings.vue";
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
const draft = ref<AgentList>(),
  saved = ref(""),
  active = ref("codex-cli"),
  busy = ref(false);
const current = computed(() => draft.value?.agents[active.value]);
const issue = ref(""),
  notice = ref(""),
  asr = ref(""),
  avatar = ref(""),
  token = ref(""),
  login = ref("未检测");
const plugin = ref<Awaited<ReturnType<typeof api.plugin>>>();
const dirty = computed(
  () =>
    !!draft.value &&
    (saved.value !== JSON.stringify(draft.value) || !!asr.value),
);
const changed = computed(() => {
  if (!draft.value || !saved.value) return [];
  const old = JSON.parse(saved.value) as AgentList;
  function route(d: AgentList, k: Cap) {
    return JSON.stringify(
      d.routes[k]?.map((id) => [id, d.agents[id]?.enabled]),
    );
  }
  return caps
    .filter(
      (k) =>
        route(old, k) !== route(draft.value!, k) ||
        (k === "asr" &&
          (!!asr.value || old.asr_workspace !== draft.value!.asr_workspace)),
    )
    .map((k) => labels[k]);
});
const valid = computed(
  () =>
    !Object.values(draft.value?.agents || {}).some(
      (a) => a.enabled && !a.capabilities.length,
    ),
);
function accept(data: AgentList) {
  draft.value = data;
  saved.value = JSON.stringify(data);
  asr.value = "";
  if (!data.agents[active.value]) active.value = "codex-cli";
}
async function refresh() {
  if (
    dirty.value &&
    !window.confirm("重新读取会放弃尚未保存的能力和顺序，确认继续？")
  )
    return;
  issue.value = "";
  try {
    accept(await api.agents());
  } catch (e) {
    issue.value = (e as Error).message;
  }
}
async function save() {
  const d = draft.value;
  if (!d || busy.value || !valid.value) return false;
  busy.value = true;
  issue.value = "";
  notice.value = "";
  try {
    accept(
      await api.configureAgents({
        expected_revision: d.revision,
        agents: d.agents,
        routes: d.routes,
        asr_workspace: d.asr_workspace,
        asr_key: asr.value || undefined,
      }),
    );
    notice.value = "已应用到全部微信账号";
    return true;
  } catch (e) {
    issue.value = (e as Error).message;
    return false;
  } finally {
    busy.value = false;
  }
}
useUnsavedChanges(dirty, save, busy);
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
  if (eligible(k).includes(el.value)) draft.value!.routes[k]!.push(el.value);
  el.value = "";
}
function move(k: Cap, i: number, delta: number) {
  const list = draft.value!.routes[k]!,
    id = list.splice(i, 1)[0];
  if (delta && id) list.splice(i + delta, 0, id);
}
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
  } catch (e) {
    issue.value = (e as Error).message;
  } finally {
    busy.value = false;
    if (action === "configure") token.value = "";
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
  <main class="console-page">
    <div class="console-heading">
      <div>
        <h1>全局 Agent</h1>
        <p>所有微信账号和会话共用这些服务</p>
      </div>
      <div class="console-actions">
        <ElButton :disabled="busy" @click="refresh">重新读取</ElButton
        ><ElButton
          type="primary"
          :disabled="busy || !dirty || !valid"
          @click="save"
          >保存配置</ElButton
        >
      </div>
    </div>
    <p v-if="issue" role="alert" class="issue">{{ issue }}</p>
    <p v-else-if="!valid" class="issue">已启用的服务至少需要勾选一项能力。</p>
    <p v-else-if="dirty" class="incoming">
      待保存 · {{ changed.join("、") || "服务能力" }}。配置会应用到全部账号。
    </p>
    <p v-else-if="notice" role="status">{{ notice }}</p>
    <div v-if="draft && current" class="dual">
      <section class="surface rail-list">
        <div class="surface-heading">
          <h2>服务列表</h2>
          <small>{{ Object.keys(draft.agents).length }} 项</small>
        </div>
        <button
          v-for="(entry, id) in draft.agents"
          :key="id"
          class="bridge-row"
          :class="{ picked: id === active }"
          @click="active = String(id)"
        >
          <div class="spread">
            <strong>{{ draft.names[id] }}</strong
            ><span class="pill" :class="{ off: !entry.enabled }">{{
              entry.enabled ? "已启用" : "已停用"
            }}</span>
          </div>
          <small>{{
            entry.capabilities.map((c) => labels[c]).join(" · ") || "未选择能力"
          }}</small>
        </button>
        <a
          href="#connections"
          class="add-api"
          @click="($refs.connections as HTMLDetailsElement).open = true"
          >＋ 管理 API 连接</a
        >
      </section>
      <section class="surface console-detail">
        <div class="spread">
          <h2>{{ draft.names[active] }}</h2>
          <ElSwitch
            v-model="current.enabled"
            :disabled="busy"
            active-text="启用"
            aria-label="启用服务"
          />
        </div>
        <div class="checks">
          <label v-for="cap in draft.supported[active]" :key="cap"
            ><input
              type="checkbox"
              :checked="current.capabilities.includes(cap)"
              :disabled="busy"
              @change="toggle(cap)"
            />{{ labels[cap] }}</label
          >
        </div>
        <p>勾选能力后，可在下方加入对应的调用顺序。取消勾选会移除该项排序。</p>
        <div v-if="active === 'codex-cli'" class="agent-extra">
          <div class="spread">
            <strong>本机登录 · {{ login }}</strong
            ><ElButton :disabled="busy" @click="check">检测登录</ElButton>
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
          <p v-if="plugin.legacy_running || plugin.billing_hold" class="issue">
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
            <ElButton :disabled="busy" @click="vidu('check')">检查更新</ElButton
            ><ElButton :disabled="busy" @click="vidu('install')">{{
              plugin.installed ? "更新插件" : "安装插件"
            }}</ElButton
            ><ElButton
              v-if="plugin.rollback"
              :disabled="busy"
              @click="vidu('rollback')"
              >回退</ElButton
            ><ElButton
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
            :disabled="busy || !avatar || !token"
            @click="vidu('configure')"
            >单独保存 Vidu 凭据</ElButton
          >
        </div>
        <div v-else-if="active === 'bailian'" class="agent-extra">
          <strong
            >语音识别 · {{ draft.asr_configured ? "已配置" : "待配置" }}</strong
          >
          <input
            v-model="draft.asr_workspace"
            class="editor-input"
            placeholder="北京工作空间 ID（可选）"
          />
          <input
            v-model="asr"
            type="password"
            class="editor-input"
            autocomplete="new-password"
            placeholder="识别 API Key，留空保留"
          />
          <BailianVoiceSettings :binding="{}" text="" config-only />
        </div>
        <h3>首选与备用顺序</h3>
        <p>从左至右尝试，跳过已停用的服务。未列出的服务不会自动加入。</p>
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
    </div>
    <details
      open
      id="connections"
      ref="connections"
      class="surface console-detail"
    >
      <summary>API 连接与测试</summary>
      <p>新增或删除连接后，请重新读取服务列表。</p>
      <ApiProfilesPanel />
    </details>
  </main>
</template>
