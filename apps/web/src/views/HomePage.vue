<script setup lang="ts">
import { computed, ref, onMounted, onBeforeUnmount } from "vue";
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
    ? "手动暂停"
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
    const data = await api.activity(page);
    if (id !== ticket) return;
    items.value = data.items;
    more.value = data.more;
    offset.value = page;
    loaded.value = true;
    if (!focus.value && items.value.length)
      focus.value = items.value[0]!.conversation_id;
  } catch (e) {
    if (id === ticket) error.value = (e as Error).message;
  }
}
function choose(a: Activity) {
  focus.value = a.conversation_id;
  void router.replace({
    query: { selected: focus.value, offset: offset.value },
  });
}
onMounted(() => {
  void load();
  timer = window.setInterval(() => {
    if (!busy.value && !document.hidden && !target.value) void load();
  }, 6000);
});
onBeforeUnmount(() => {
  ticket++;
  clearInterval(timer);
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
            : a.preview) +
          "\n" +
          consequences[action] +
          "确认继续？",
      )
    )
      return;
    if (action === "retry" && rid)
      await api.retryAi(aid, cid, rid, crypto.randomUUID());
    else if (action === "send" && rid) await api.retryDelivery(aid, cid, rid);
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
  <main class="console-page">
    <div class="console-heading">
      <div>
        <h1>运行总览</h1>
        <p>所有微信账号的回复与待办</p>
      </div>
      <ElButton
        :disabled="busy"
        @click="
          error = '';
          load();
        "
        >刷新</ElButton
      >
    </div>
    <div class="bridge-accounts">
      <RouterLink
        v-for="a in store.accounts"
        :key="a.account_id || a.wxid || a.reason"
        :to="
          a.account_id
            ? '/workspace/' + a.account_id + '/overview'
            : '/accounts'
        "
      >
        <i :class="{ online: a.source_state === 'online' }" />{{
          a.nickname || a.wxid || "未知账号"
        }}
        <small>{{ a.source_state === "online" ? "在线" : "离线" }}</small>
      </RouterLink>
      <RouterLink v-if="!store.accounts.length" to="/accounts"
        >查看微信账号 →</RouterLink
      >
    </div>
    <p v-if="error" role="alert" class="issue">{{ error }}</p>
    <div class="dual">
      <section class="surface rail-list">
        <div class="surface-heading">
          <h2>回复动态</h2>
          <small>异常优先</small>
        </div>
        <button
          v-for="a in items"
          :key="a.conversation_id"
          class="bridge-row"
          :class="{ picked: selected === a }"
          @click="choose(a)"
        >
          <div class="spread">
            <strong>{{ a.name }}</strong
            ><span class="pill" :class="{ issue: a.attention }">{{
              status(a)
            }}</span>
          </div>
          <p>{{ a.preview || "暂无待处理消息" }}</p>
          <div class="spread">
            <small
              >{{ nick(a.account_id) }} ·
              {{ a.memory_only ? "记忆" : "回复" }}</small
            ><small>{{ time(a.started_at) }}</small>
          </div>
        </button>
        <div v-if="!items.length" class="empty">
          {{ loaded ? "暂无运行记录" : "正在读取动态…" }}
        </div>
        <div v-if="more || offset" class="console-actions">
          <ElButton
            :disabled="!offset"
            @click="
              focus = '';
              load(offset - 40);
            "
            >上一页</ElButton
          ><ElButton
            :disabled="!more"
            @click="
              focus = '';
              load(offset + 40);
            "
            >下一页</ElButton
          >
        </div>
      </section>
      <section v-if="selected" class="surface console-detail">
        <div class="spread">
          <div>
            <small>{{ nick(selected.account_id) }}</small>
            <h2>{{ selected.name }}</h2>
          </div>
          <span class="pill" :class="{ issue: selected.attention }">{{
            status(selected)
          }}</span>
        </div>
        <p class="incoming">{{ selected.preview || "等待新消息" }}</p>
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
        <p v-if="selected.delivery === 'unknown'" class="issue">
          请先在微信中核对发送结果，再进入会话确认。系统不会自动重发。
        </p>
        <p v-else-if="selected.error" class="issue">{{ selected.error }}</p>
        <div class="console-actions">
          <ElButton
            v-if="selected.delivery === 'failed'"
            type="primary"
            :disabled="busy || selected.manual"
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
            :disabled="busy || selected.manual"
            @click="act(selected, 'retry')"
            >重试{{ selected.memory_only ? "记忆" : "生成" }}</ElButton
          >
          <ElButton
            v-if="selected.enabled"
            :disabled="busy"
            @click="act(selected, selected.manual ? 'resume' : 'pause')"
            >{{ selected.manual ? "恢复 AI" : "暂停 AI" }}</ElButton
          >
          <RouterLink
            :to="{
              path: '/workspace/' + selected.account_id + '/conversations',
              query: { conversation: selected.conversation_id, offset },
            }"
            >进入会话 →</RouterLink
          >
        </div>
      </section>
      <section v-else class="surface empty">
        <img src="/favicon.svg" alt="" width="54" />
        <h2>从微信会话开始</h2>
        <p>连接微信账号，选择会话并开启 AI，即可在这里查看处理进度。</p>
        <RouterLink to="/accounts">管理微信账号 →</RouterLink>
      </section>
    </div>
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
