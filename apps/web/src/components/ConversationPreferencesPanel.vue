<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { ElSelect, ElOption } from "element-plus";
import "element-plus/es/components/select/style/css";
import "element-plus/es/components/option/style/css";
import TextStudio from "./TextStudio.vue";
import { mergeMemory, draftPrefix } from "../text-edits";
import {
  api,
  ApiFailure,
  type Message,
  type Conversation,
  type ConversationPreferences,
} from "../api";
import { onChange } from "../api/events";
import { useRoleCardsStore } from "../stores/role-cards";
import { settingsError } from "../role-cards";
import { useUnsavedChanges } from "../unsaved-changes";

const props = defineProps<{
  accountId: string;
  conversation: Conversation;
  editMemory?: boolean;
}>();
const emit = defineEmits<{
  back: [];
  saved: [value: ConversationPreferences];
}>();
const cards = useRoleCardsStore();
const original = ref<ConversationPreferences | null>(null);
const role = ref<string | null>(null);
const memory = ref("");
const studio = ref(false),
  conflict = ref<ConversationPreferences>(),
  quotes = ref<Message[]>([]);
const memoryId = computed(
  () => "memory/" + props.accountId + "/" + props.conversation.conversation_id,
);
async function editMemory() {
  studio.value = true;
  const id = memoryId.value;
  try {
    const messages = await api.messages(
      props.accountId,
      props.conversation.conversation_id,
    );
    if (memoryId.value === id) quotes.value = messages.items || [];
  } catch {
    quotes.value = [];
  }
}
function resolve(value: string) {
  if (!original.value || !conflict.value) return;
  original.value.memory = conflict.value.memory;
  original.value.memory_revision = conflict.value.memory_revision;
  memory.value = value;
  conflict.value = undefined;
  error.value = "";
}
function exitStudio() {
  studio.value = false;
  if (props.editMemory && !dirty.value) emit("back");
}

const scanInterval = ref(2);
const maxRetries = ref(10);
const proactiveEnabled = ref(false);
const proactiveThreshold = ref(20);
const isGroup = computed(() => props.conversation.category === "group");
const savedThreshold = computed(() =>
  isGroup.value && proactiveEnabled.value ? proactiveThreshold.value : 0,
);
const validFrequency = computed(
  () =>
    Number.isInteger(scanInterval.value) &&
    Number.isInteger(maxRetries.value) &&
    maxRetries.value >= 0 &&
    maxRetries.value <= 100 &&
    scanInterval.value >= 1 &&
    scanInterval.value <= 3600 &&
    (!proactiveEnabled.value ||
      (Number.isInteger(proactiveThreshold.value) &&
        proactiveThreshold.value >= 1 &&
        proactiveThreshold.value <= 1000)),
);
const loading = ref(false);
const saving = ref(false);
const error = ref("");
const notice = ref("");
const externalChange = ref(false);
const busy = computed(() => loading.value || saving.value);
const dirty = computed(
  () =>
    !!original.value &&
    (role.value !== original.value.role_card_code ||
      memory.value !== original.value.memory ||
      maxRetries.value !== (original.value.ai_max_retries ?? 10) ||
      scanInterval.value !== (original.value.scan_interval_seconds ?? 2) ||
      savedThreshold.value !==
        (original.value.group_proactive_message_threshold ?? 0)),
);
const beforeLeave = useUnsavedChanges(dirty, save, saving);
let generation = 0;
let reloadAfterSave = false;
void cards.load();

async function load(preserve = false) {
  const aid = props.accountId,
    cid = props.conversation.conversation_id;
  const ticket = ++generation;
  loading.value = true;
  error.value = "";
  if (!preserve) notice.value = "";
  if (!preserve) {
    original.value = null;
    quotes.value = [];
    studio.value = false;
    conflict.value = undefined;
    role.value = null;
    memory.value = "";
    scanInterval.value = 2;
    maxRetries.value = 10;
    proactiveEnabled.value = false;
    proactiveThreshold.value = 20;
  }
  try {
    const result = await api.preferences(aid, cid);
    if (ticket !== generation) return;
    // A user can start typing while a notification-driven read is in flight.
    if (preserve && dirty.value) {
      externalChange.value =
        externalChange.value ||
        result.revision !== original.value?.revision ||
        result.memory_revision !== original.value?.memory_revision;
      if (original.value) original.value.effective = result.effective;
      return;
    }
    if (!original.value && props.editMemory) void editMemory();
    original.value = result;
    role.value = result.role_card_code;
    memory.value = result.memory;
    scanInterval.value = result.scan_interval_seconds ?? 2;
    maxRetries.value = result.ai_max_retries ?? 10;
    proactiveEnabled.value =
      (result.group_proactive_message_threshold ?? 0) > 0;
    proactiveThreshold.value = result.group_proactive_message_threshold || 20;
    externalChange.value = false;
  } catch (cause) {
    if (ticket === generation) error.value = settingsError(cause);
  } finally {
    if (ticket === generation) loading.value = false;
  }
}
watch(
  () => [props.accountId, props.conversation.conversation_id],
  () => void load(),
  { immediate: true },
);
watch(
  dirty,
  () => {
    notice.value = "";
  },
  { flush: "sync" },
);

async function save(): Promise<boolean> {
  if (!original.value || busy.value) return false;
  if (!validFrequency.value) {
    error.value =
      "重试次数需为 0–100 的整数，扫描间隔需为 1–3600 的整数，群聊条数需为 1–1000 的整数。";
    return false;
  }
  if (conflict.value) {
    studio.value = true;
    return false;
  }
  if (!dirty.value) return true;
  const ticket = generation;
  saving.value = true;
  error.value = notice.value = "";
  try {
    const body: Parameters<typeof api.savePreferences>[0] = {
      account_id: props.accountId,
      conversation_id: props.conversation.conversation_id,
      expected_revision: original.value.revision,
      ...(maxRetries.value !== (original.value.ai_max_retries ?? 10)
        ? { ai_max_retries: maxRetries.value }
        : {}),
      ...(scanInterval.value !== (original.value.scan_interval_seconds ?? 2)
        ? { scan_interval_seconds: scanInterval.value }
        : {}),
      ...(savedThreshold.value !==
      (original.value.group_proactive_message_threshold ?? 0)
        ? { group_proactive_message_threshold: savedThreshold.value }
        : {}),
      ...(role.value !== original.value.role_card_code
        ? { role_card_code: role.value }
        : {}),
      ...(memory.value !== original.value.memory
        ? {
            memory: memory.value,
            expected_memory_revision: original.value.memory_revision,
          }
        : {}),
    };
    let result: ConversationPreferences | undefined;
    const originalMemory = original.value.memory;
    for (let attempt = 0; !result; attempt++) {
      try {
        result = await api.savePreferences(body);
      } catch (e) {
        if (
          !(e instanceof ApiFailure) ||
          e.code !== "ai_memory_conflict" ||
          body.memory === undefined ||
          attempt >= 3
        )
          throw e;
        const latest = await api.preferences(
          body.account_id,
          body.conversation_id,
        );
        if (ticket !== generation) return false;
        if (latest.revision !== body.expected_revision)
          throw new Error("会话设置也已变更，草稿已保留，请核对后重新加载。");
        const merged = mergeMemory(originalMemory, memory.value, latest.memory);
        if (merged === null) {
          conflict.value = latest;
          if (!studio.value) void editMemory();
          error.value = "记忆有重叠修改，请核对后保存。";
          return false;
        }
        body.memory = merged;
        body.expected_memory_revision = latest.memory_revision;
      }
    }
    if (ticket !== generation) return false;
    try {
      sessionStorage.removeItem(draftPrefix + memoryId.value);
    } catch {}
    original.value = result;
    role.value = result.role_card_code;
    memory.value = result.memory;
    scanInterval.value = result.scan_interval_seconds ?? 2;
    maxRetries.value = result.ai_max_retries ?? 10;
    proactiveEnabled.value =
      (result.group_proactive_message_threshold ?? 0) > 0;
    proactiveThreshold.value = result.group_proactive_message_threshold || 20;
    externalChange.value = false;
    notice.value = "会话设置已保存";
    emit("saved", result);
    return true;
  } catch (cause) {
    if (ticket === generation) error.value = settingsError(cause);
    return false;
  } finally {
    if (ticket === generation) {
      saving.value = false;
      if (reloadAfterSave) {
        reloadAfterSave = false;
        void load(true);
      }
    }
  }
}
async function reload() {
  if (await beforeLeave()) await load();
}
const unsubscribe = onChange((event) => {
  if (event.account_id && event.account_id !== props.accountId) return;
  const relevant =
    event.type === "ready" ||
    event.type === "resync" ||
    (event.resources?.some((r) =>
      [
        "conversation_preferences",
        "ai_defaults",
        "role_cards",
        "api_profiles",
      ].includes(r),
    ) &&
      (!event.conversation_ids?.length ||
        event.conversation_ids.includes(props.conversation.conversation_id)));
  if (!relevant) return;
  if (saving.value) {
    reloadAfterSave = true;
    return;
  }
  if (dirty.value && event.account_id) externalChange.value = true;
  void load(true);
});
onBeforeUnmount(() => {
  generation++;
  unsubscribe();
});
defineExpose({ beforeLeave, editMemory });
</script>

<template>
  <section
    class="conversation-preferences"
    aria-label="单会话设置"
    :aria-busy="busy"
  >
    <header class="preferences-heading">
      <div>
        <p class="eyebrow">会话设置</p>
        <h3>{{ conversation.name }}</h3>
      </div>
      <ElButton @click="emit('back')">返回聊天</ElButton>
    </header>
    <p class="settings-note">
      仅应用于当前账号的此会话。关闭 AI 或更换角色卡都会保留记忆。
    </p>
    <p v-if="error" class="conversation-alert" role="alert">
      {{ error }} <ElButton :disabled="busy" @click="reload">重新加载</ElButton>
    </p>
    <p v-if="loading" role="status">正在读取设置…</p>
    <p v-if="externalChange" class="conversation-alert">
      设置已在其他位置变更，当前草稿保留。<ElButton
        :disabled="busy"
        @click="reload"
        >重新加载</ElButton
      >
    </p>
    <form v-if="original" @submit.prevent="save">
      <div class="editor-actions editor-savebar">
        <ElButton
          native-type="submit"
          type="primary"
          :loading="saving"
          :disabled="loading || !validFrequency"
          >保存会话设置</ElButton
        ><span v-if="dirty" class="unsaved-label">未保存</span
        ><span v-if="notice" role="status" class="save-notice">{{
          notice
        }}</span>
      </div>
      <fieldset class="editor-fields" :disabled="busy">
        <label class="editor-field"
          ><span>AI 失败后额外重试次数</span
          ><input
            v-model.number="maxRetries"
            type="number"
            aria-label="AI 失败后额外重试次数"
            min="0"
            max="100"
            step="1"
            :disabled="busy"
            class="editor-input"
          /><small
            >先依次尝试适用的 Agent，全部失败后默认再重试 10 次，次数由所有
            Agent 共用。 0
            为关闭额外重试，仍会尝试备用。修改对下一轮请求生效。</small
          ></label
        >
        <label class="editor-field">
          <span>扫描微信频率 <small>秒</small></span>
          <input
            v-model.number="scanInterval"
            class="editor-input"
            type="number"
            min="1"
            max="3600"
            step="1"
            required
            aria-label="扫描微信频率（秒）"
          />
          <small
            >每隔指定秒数扫描此会话，关闭 AI 后仍继续扫描和归档。被 @
            的消息也在扫描时发现。</small
          >
        </label>
        <div v-if="isGroup" class="editor-field">
          <span>调用 API 频率</span>
          <label
            ><input v-model="proactiveEnabled" type="checkbox" />
            启用群聊主动调用</label
          >
          <label v-if="proactiveEnabled" class="editor-field">
            <span>每累计多少条未处理消息调用</span>
            <input
              v-model.number="proactiveThreshold"
              class="editor-input"
              type="number"
              min="1"
              max="1000"
              step="1"
              required
              aria-label="累计消息条数"
            />
            <small
              >只计其他人的实时有效消息。达到条数后调用 AI，AI
              可以选择不发言。</small
            >
          </label>
          <small
            >关闭后普通群消息只积累上下文；被 @ 时仍会调用 AI。AI
            总开关需保持开启。</small
          >
        </div>
        <label class="editor-field" for="conversation-role"
          ><span>角色卡</span></label
        >
        <ElSelect
          id="conversation-role"
          :model-value="role ?? ''"
          :disabled="busy"
          filterable
          clearable
          placeholder="使用全局默认角色卡"
          aria-label="角色卡"
          class="role-select"
          @update:model-value="role = $event || null"
        >
          <ElOption
            value=""
            :label="`使用全局默认${cards.items.find((c) => c.is_default) ? ' · ' + cards.items.find((c) => c.is_default)!.name : '（未设置）'}`"
          />
          <ElOption
            v-for="card in cards.items"
            :key="card.card_code"
            :value="card.card_code"
            :label="`${card.name} · ${card.card_code}`"
          />
          <ElOption
            v-if="role && !cards.items.some((c) => c.card_code === role)"
            :value="role"
            :label="`当前角色 · ${role}`"
            disabled
          />
        </ElSelect>
        <p v-if="cards.error" class="conversation-alert" role="alert">
          角色卡列表读取失败，当前选择已保留。<ElButton @click="cards.load"
            >重试角色卡</ElButton
          >
        </p>
        <p class="settings-note">
          全局文字 Agent ·
          {{ original.effective?.active_api_profile_name || "未配置" }}
          <RouterLink to="/agents">管理全局 Agent</RouterLink>
        </p>
        <ElButton @click="editMemory">全屏编辑记忆</ElButton>
        <label class="editor-field memory-field"
          ><span>记忆 <small>可随时编辑，保存后仅存于本机</small></span
          ><textarea
            v-model="memory"
            class="editor-input memory-editor"
            rows="7"
            placeholder="尚无记忆，可在此手动填写。"
          />
        </label>
      </fieldset>
    </form>
    <TextStudio
      v-if="studio && original"
      :title="conversation.name"
      :identity="memoryId"
      :fields="[
        {
          key: 'memory',
          label: '会话记忆',
          text: memory,
          base: original.memory,
        },
      ]"
      start="memory"
      :messages="quotes"
      :role-code="original.effective?.role_card_code || undefined"
      :busy="busy"
      :dirty="dirty"
      :error="error"
      :save="save"
      :conflict="conflict?.memory"
      @resolve="resolve"
      @change="(_, value) => (memory = value)"
      @close="exitStudio"
    />
  </section>
</template>
