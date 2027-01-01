<script setup lang="ts">
import { computed, ref, onMounted, onBeforeUnmount, watch } from "vue";
import AccountAvatar from "../components/AccountAvatar.vue";
import ConversationPreferencesPanel from "../components/ConversationPreferencesPanel.vue";
import MessageHistory from "../components/MessageHistory.vue";
import { useRoleCardsStore } from "../stores/role-cards";
import type { ConversationPreferences } from "../api";
import { useRoute, useRouter } from "vue-router";
import { api, type Activity, type PauseOp } from "../api";
import { useAccountsStore } from "../stores/accounts";
const store = useAccountsStore(),
  route = useRoute(),
  router = useRouter();
const offset = ref(Math.max(0, Number(route.query.offset) || 0)),
  more = ref(false);
const items = ref<Activity[]>([]),
  error = ref(""),
  busy = ref(false),
  loaded = ref(false);
const focus = ref(String(route.query.selected || ""));
const selected = computed(
  () =>
    items.value.find((a) => a.conversation_id === focus.value) ||
    items.value[0],
);
const filter = ref<"all" | "pending" | "paused">("all");
const counts = ref<Record<string, number>>({}),
  account = ref(String(route.query.account || "")),
  query = ref("");
const searchInput = ref<HTMLInputElement>(),
  details = ref(false),
  showChat = ref(false);
const settings = ref<"memory" | "settings">();
const panel = ref<InstanceType<typeof ConversationPreferencesPanel>>();
const prefs = ref<ConversationPreferences>();
const cards = useRoleCardsStore();
const filters = [
  ["all", "全部"],
  ["pending", "待处理"],
  ["paused", "已暂停"],
] as const;
const mediaSteps = computed(() => {
  const videos = new Map<string, number>();
  return Object.entries(selected.value?.steps || {}).map(([key, value]) => {
    const split = key.lastIndexOf("/");
    const id = key.slice(0, split);
    let label = key.slice(split + 1);
    if (label === "视频" || /s (画面|对白)$/.test(label)) {
      if (!videos.has(id)) videos.set(id, videos.size + 1);
      label =
        "视频 " + videos.get(id) + (label === "视频" ? "" : " · " + label);
    }
    return { key, value, label };
  });
});
watch(account, (id) => {
  if (id) store.select(id);
});
const nick = (id: string) => {
  const a = store.accounts.find((a) => a.account_id === id);
  return a?.nickname || a?.wxid || id;
};
const names: Record<string, string> = {
  unknown: "待核对",
  sent: "已发送",
  failed: "失败",
  running: "处理中",
  queued: "排队中",
  sending: "发送中",
  idle: "等待来信",
  completed: "已完成",
  cancelled: "已取消",
  conflicted: "记忆冲突",
  suspended: "已挂起",
  empty: "暂无新消息",
  not_required: "无需发送",
};
const status = (a: Activity) =>
  a.manual
    ? "已暂停"
    : a.paused && !a.attention
      ? "自动暂停"
      : a.delivery === "failed"
        ? "未发出"
        : a.delivery !== "not_required"
          ? names[a.delivery]
          : a.status === "failed"
            ? "待重试"
            : names[a.status];
const time = (d: string | null) =>
  d
    ? new Date(d).toLocaleString("zh-CN", {
        month: "numeric",
        day: "numeric",
        hour: "2-digit",
        minute: "2-digit",
      })
    : "";
let ticket = 0,
  timer: number;
async function load(page = offset.value) {
  const id = ++ticket;

  try {
    const data = await api.activity(
      page,
      account.value,
      query.value.trim(),
      filter.value,
    );
    if (id !== ticket) return;
    if (settings.value || target.value) return;
    if (!data.items?.length && page > 0) return void load(page - 40);
    const previousIndex = items.value.findIndex(
      (i) => i.conversation_id === focus.value,
    );
    items.value = data.items || [];
    counts.value = data.counts || {};

    more.value = data.more;
    offset.value = page;
    loaded.value = true;
    if (!items.value.some((a) => a.conversation_id === focus.value)) {
      const next =
        items.value[
          Math.max(0, Math.min(previousIndex, items.value.length - 1))
        ];
      focus.value = next?.conversation_id || "";
      if (!next) showChat.value = false;
    }
  } catch (e) {
    if (id === ticket) error.value = (e as Error).message;
  }
}
let prefTicket = 0;
async function readPrefs() {
  const n = ++prefTicket,
    a = selected.value;
  prefs.value = undefined;
  if (!a?.conversation || a.conversation.is_container) return;
  try {
    const result = await api.preferences(a.account_id, a.conversation_id);
    if (n === prefTicket) prefs.value = result;
  } catch (e) {
    if (n === prefTicket) error.value = (e as Error).message;
  }
}
watch(
  () =>
    [
      selected.value?.account_id,
      selected.value?.conversation_id,
      selected.value?.conversation?.preferences_revision,
    ].join("/"),
  () => {
    details.value = false;
    void readPrefs();
  },
);
let debounce: number;
watch([query, filter, account], () => {
  clearTimeout(debounce);
  ticket++;
  focus.value = "";
  showChat.value = false;
  debounce = window.setTimeout(() => void load(0), query.value ? 260 : 0);
});
function shortcut(e: KeyboardEvent) {
  if (
    e.key === "/" &&
    !settings.value &&
    !target.value &&
    !/INPUT|TEXTAREA|SELECT/.test((e.target as HTMLElement).tagName)
  ) {
    e.preventDefault();
    searchInput.value?.focus();
  }
}
async function closePanel() {
  if (panel.value && !(await panel.value.beforeLeave())) return;
  settings.value = undefined;
  await Promise.all([readPrefs(), load()]);
}
async function update(patch: {
  role_card_code?: string | null;
  ai_enabled?: boolean;
}) {
  const a = selected.value,
    p = prefs.value;
  if (
    !a ||
    !p ||
    busy.value ||
    p.account_id !== a.account_id ||
    p.conversation_id !== a.conversation_id
  )
    return;
  if (
    patch.ai_enabled &&
    !window.confirm(
      nick(a.account_id) +
        " · " +
        a.name +
        "\n启用后可能自动发送微信，确认启用？",
    )
  )
    return;
  busy.value = true;
  error.value = "";
  try {
    const data = await api.savePreferences({
      account_id: a.account_id,
      conversation_id: a.conversation_id,
      expected_revision: p.revision,
      ...patch,
    });
    if (selected.value === a) {
      prefs.value = data;
      a.enabled = data.ai_enabled;
    }
    await load();
  } catch (e) {
    error.value = (e as Error).message;
    await readPrefs();
  } finally {
    busy.value = false;
  }
}
function choose(a: Activity) {
  showChat.value = true;
  error.value = "";
  focus.value = a.conversation_id;
  void router.replace({
    query: {
      selected: focus.value,
      offset: offset.value,
      account: account.value,
    },
  });
}
onMounted(() => {
  void load();
  void cards.load();
  window.addEventListener("keydown", shortcut);
  timer = window.setInterval(() => {
    if (
      !busy.value &&
      !document.hidden &&
      !target.value &&
      !settings.value &&
      !query.value.trim()
    )
      void load();
  }, 6000);
});
onBeforeUnmount(() => {
  ticket++;
  clearInterval(timer);
  clearTimeout(debounce);
  window.removeEventListener("keydown", shortcut);
});
const target = ref<Activity>(),
  choice = ref<PauseOp>("memory"),
  count = ref(0),
  through = ref(0);
const options = [
  ["memory", "仅更新记忆", "保留消息内容，不补发微信。"],
  ["merge", "合并补充回复", "仅对符合条件的消息生成一轮回复并发出微信。"],
  ["ignore", "忽略", "只保留聊天记录，跳过记忆和回复。"],
];
async function act(a: Activity, action: string) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  const { account_id: aid, conversation_id: cid, run_id: rid } = a;
  try {
    if (action === "resume") {
      const pending = await api.pause(aid, cid, "inspect");
      count.value = pending.count;
      through.value = pending.through;
      choice.value = "memory";
      target.value = a;
      return;
    }
    const consequences: Record<string, string> = {
      retry: a.memory_only
        ? "重试更新记忆，不会发送微信。"
        : "重新生成回复，成功后将按规则发送微信。",
      confirmed_sent: "我已在微信核对并确认这部分已发送，继续处理其余分段。",
      abandoned: "结束本轮发送，不补发剩余内容。",
      send: "仅发送上次明确未发出的部分，不重新生成。",
      merge: "合并这批消息并发送一轮微信回复。",
    };
    if (
      consequences[action] &&
      !window.confirm(
        nick(aid) +
          " · " +
          a.name +
          "\n" +
          (action === "merge"
            ? "暂停期间收到 " + count.value + " 条消息"
            : a.reply || a.preview) +
          "\n" +
          consequences[action] +
          "确认继续？",
      )
    )
      return;
    if (action === "retry" && rid)
      await api.retryAi(aid, cid, rid, crypto.randomUUID());
    else if (action === "send" && rid) await api.retryDelivery(aid, cid, rid);
    else if (rid && (action === "confirmed_sent" || action === "abandoned"))
      await api.resolveDelivery(aid, cid, rid, action);
    else await api.pause(aid, cid, action as PauseOp, through.value);
    target.value = undefined;
    await load();
  } catch (e) {
    target.value = undefined;
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
</script>

<template>
  <main class="inbox console-page" :class="{ reading: showChat }">
    <section class="threads">
      <div class="thread-controls">
        <div class="spread">
          <h1>会话</h1>
          <button
            class="text-action"
            :disabled="busy"
            @click="
              error = '';
              load();
            "
          >
            刷新
          </button>
        </div>
        <select
          v-model="account"
          aria-label="筛选微信账号"
          class="editor-input"
        >
          <option value="">
            全部账号 ·
            {{
              store.accounts.filter((a) => a.source_state === "online").length
            }}
            个在线
          </option>
          <option
            v-for="a in store.accounts.filter((a) => a.account_id)"
            :key="a.account_id!"
            :value="a.account_id"
          >
            {{ nick(a.account_id!) }} ·
            {{ a.source_state === "online" ? "在线" : "离线" }}
          </option>
        </select>
        <input
          ref="searchInput"
          class="editor-input"
          type="search"
          v-model="query"
          placeholder="搜索会话或消息　 /"
          aria-label="搜索会话或消息"
          maxlength="100"
        />
        <div class="thread-tabs">
          <button
            v-for="[id, label] in filters"
            :key="id"
            :aria-pressed="filter === id"
            @click="filter = id"
          >
            {{ label }} {{ counts[id] || "" }}
          </button>
        </div>
      </div>
      <div class="thread-list">
        <button
          v-for="a in items"
          :key="a.conversation_id"
          :disabled="busy"
          class="bridge-row thread"
          :class="{ picked: selected === a }"
          @click="choose(a)"
        >
          <AccountAvatar
            :account="{ nickname: a.name, avatar: a.conversation?.avatar }"
            :size="42"
          />
          <div>
            <div class="spread">
              <strong>{{ a.name }}</strong
              ><small>{{
                time(a.conversation?.last_message_at || a.started_at)
              }}</small>
            </div>
            <p>
              <span
                v-if="a.attention || a.paused || a.manual"
                class="flag"
                :class="{ urgent: a.delivery === 'unknown' }"
                >{{ status(a) }}</span
              >{{ a.preview || "暂无消息" }}
            </p>
            <small v-if="!account && store.accounts.length > 1">{{
              nick(a.account_id)
            }}</small>
          </div>
        </button>
        <div v-if="!items.length" class="empty">
          {{ loaded ? "暂无匹配的会话" : "正在读取会话…" }}
          <p v-if="error" role="alert">{{ error }}</p>
          <RouterLink to="/accounts">管理微信账号 →</RouterLink>
        </div>
        <div v-if="offset || more" class="console-actions">
          <ElButton :disabled="!offset" @click="load(offset - 40)"
            >上一页</ElButton
          ><ElButton :disabled="!more" @click="load(offset + 40)"
            >下一页</ElButton
          >
        </div>
      </div>
    </section>
    <section class="chat" v-if="selected">
      <header class="spread chat-heading">
        <button class="text-action back-list" @click="showChat = false">
          ← 会话
        </button>
        <div>
          <h2>{{ selected.name }}</h2>
          <small
            >{{ nick(selected.account_id) }} ·
            {{
              selected.conversation?.category === "group"
                ? prefs?.group_proactive_message_threshold
                  ? "群聊主动回复"
                  : "仅 @ 时触发"
                : status(selected)
            }}</small
          >
        </div>
        <div
          class="console-actions"
          v-if="selected.conversation && !selected.conversation.is_container"
        >
          <select
            class="editor-input"
            aria-label="切换角色卡"
            :disabled="!prefs || busy"
            :value="prefs?.role_card_code || ''"
            @change="
              update({
                role_card_code:
                  ($event.target as HTMLSelectElement).value || null,
              });
              ($event.target as HTMLSelectElement).value =
                prefs?.role_card_code || '';
            "
          >
            <option value="">
              默认 ·
              {{ cards.items.find((c) => c.is_default)?.name || "未设置" }}
            </option>
            <option
              v-for="c in cards.items"
              :key="c.card_code"
              :value="c.card_code"
            >
              {{ c.name }}
            </option>
          </select>
          <ElSwitch
            aria-label="自动回复"
            active-text="自动回复"
            :disabled="busy || !prefs"
            :model-value="selected.enabled"
            @change="update({ ai_enabled: !!$event })"
          />
          <button class="text-action" @click="settings = 'memory'">记忆</button>
          <button class="text-action" @click="settings = 'settings'">
            设置
          </button>
        </div>
      </header>
      <p v-if="error" class="issue" role="alert">{{ error }}</p>
      <MessageHistory
        compact
        v-if="selected.conversation"
        :account-id="selected.account_id"
        :conversation="selected.conversation"
      />
      <div v-else class="incoming">{{ selected.preview }}</div>
      <section
        class="action-card"
        v-if="selected.enabled || selected.attention || selected.run_id"
      >
        <div class="spread">
          <strong>{{
            selected.delivery === "unknown"
              ? "发送结果待核对"
              : selected.error || status(selected)
          }}</strong>
          <button class="text-action" @click="details = !details">
            {{ details ? "收起详情" : "处理详情" }} ›
          </button>
        </div>
        <div v-if="details">
          <h3>处理进度</h3>
          <div
            v-for="{ key, value, label } in mediaSteps"
            :key="key"
            class="step"
          >
            <span>{{ label }}</span
            ><b>{{ value }}</b>
          </div>
          <div class="step">
            <span
              >{{ selected.memory_only ? "更新记忆" : "文字生成" }} ·
              {{ selected.profile || "未开始" }}</span
            ><b>{{ names[selected.status] }}</b>
          </div>
          <div class="step">
            <span>微信发送</span><b>{{ names[selected.delivery] }}</b>
          </div>

          <RouterLink
            :to="{
              path: '/workspace/' + selected.account_id + '/conversations',
              query: { conversation: selected.conversation_id, offset },
            }"
            >完整处理记录 →</RouterLink
          >
        </div>
        <template v-if="selected.delivery === 'unknown'">
          <p class="issue">请先在微信中核对发送结果。系统不会自动重发。</p>
          <blockquote>
            {{ selected.reply || "请查看完整处理记录中的分段内容" }}
          </blockquote>
          <div class="console-actions">
            <ElButton :disabled="busy" @click="act(selected, 'confirmed_sent')"
              >已核对，确认已发送</ElButton
            ><ElButton :disabled="busy" @click="act(selected, 'abandoned')"
              >结束本轮，不补发</ElButton
            >
          </div>
        </template>
        <div v-else class="console-actions">
          <ElButton
            v-if="selected.delivery === 'failed'"
            type="primary"
            :disabled="busy || selected.manual || !selected.enabled"
            @click="act(selected, 'send')"
            >重试未发送部分</ElButton
          >
          <ElButton
            v-else-if="
              selected.enabled &&
              ['failed', 'conflicted'].includes(selected.status) &&
              selected.delivery === 'not_required'
            "
            type="primary"
            :disabled="busy || selected.manual || !selected.enabled"
            @click="act(selected, 'retry')"
            >重试{{ selected.memory_only ? "记忆" : "生成" }}</ElButton
          >
          <ElButton
            v-if="selected.enabled && (!selected.paused || selected.manual)"
            :disabled="busy"
            @click="act(selected, selected.manual ? 'resume' : 'pause')"
            >{{ selected.manual ? "恢复 AI" : "暂停 AI" }}</ElButton
          >
        </div>
      </section>
      <div
        class="drawer-shade"
        v-if="settings && selected.conversation"
        @click.self="closePanel"
      >
        <div class="sheet preferences-sheet">
          <ConversationPreferencesPanel
            ref="panel"
            :account-id="selected.account_id"
            :conversation="selected.conversation"
            :edit-memory="settings === 'memory'"
            @back="closePanel"
            @saved="prefs = $event"
          />
        </div>
      </div>
    </section>
    <section v-else class="empty">
      <h2>微信工作台</h2>
      <p>
        {{ filter === "pending" ? "待处理会话已清空" : "选择会话查看聊天记录" }}
      </p>
      <RouterLink to="/accounts">微信账号与同步 →</RouterLink>
    </section>
    <div
      v-if="target"
      class="console-overlay"
      @keydown.esc="target = undefined"
      @click.self="target = undefined"
    >
      <section
        class="surface console-detail"
        role="dialog"
        aria-modal="true"
        aria-label="恢复 AI"
      >
        <h2>恢复 AI · {{ target.name }}</h2>
        <p>{{ nick(target.account_id) }} · 暂停期间收到 {{ count }} 条消息</p>
        <label
          v-for="[key, label, hint] in options"
          :key="key"
          class="radio-row"
          ><input
            v-model="choice"
            type="radio"
            name="recovery"
            :value="key"
          /><span
            >{{ label }}<small>{{ hint }}</small></span
          ></label
        >
        <div class="console-actions">
          <ElButton @click="target = undefined">取消</ElButton
          ><ElButton
            type="primary"
            :disabled="busy"
            @click="act(target, choice)"
            >确认恢复</ElButton
          >
        </div>
      </section>
    </div>
  </main>
</template>
