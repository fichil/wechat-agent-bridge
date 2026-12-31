<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from "vue";
import { api, type Conversation, type RunList } from "../api";
import { onChange } from "../api/events";
import { settingsError } from "../role-cards";
import MediaPreview from "./MediaPreview.vue";
import AudioPreview from "./AudioPreview.vue";
import AiProcessingDetails from "./AiProcessingDetails.vue";
const props = defineProps<{
  accountId: string;
  conversation: Pick<Conversation, "conversation_id" | "ai_enabled" | "name">;
}>();
function mediaFetcher(runId: string, index: number) {
  const aid = props.accountId,
    cid = props.conversation.conversation_id;
  return () => api.replyMedia(aid, cid, runId, index);
}
const data = ref<RunList | null>(null);
const error = ref("");
const busy = ref(false);
const capability = ref<Awaited<ReturnType<typeof api.sendCapability>> | null>(
  null,
);
const deliveryNames: Record<string, string> = {
  not_required: "无需发送",
  queued: "等待发送",
  sending: "发送中",
  sent: "已发送",
  failed: "发送失败（明确未发出）",
  unknown: "发送结果不确定",
  cancelled: "已取消后续发送",
};
const deliveryReasons: Record<string, string> = {
  native_completed: "微信原生接口已确认完成",
  native_archive_confirmed: "原生完成结果与本会话归档已匹配",
  native_rejected: "微信原生接口拒绝了发送，明确未发出",
  native_media_invalid: "待发送媒体校验失败，尚未提交微信",
  native_result_uncertain: "提交后未取得确定结果，需要核对微信",
  send_interrupted: "服务在发送结果确认前中断，需要核对微信",
  send_unknown_isolated: "已自动隔离本条未知回复，不会重发，新消息可继续处理",
  unknown_reply_stopped: "本条回复有分段结果未知，已停止其余分段",
  reply_recovery_cutoff: "恢复前的积压回复已停止，仅处理恢复后的新消息",
  ai_disabled: "会话自动回复已关闭",
  group_proactive_disabled: "群聊主动调用已关闭",
  user_confirmed: "已由你核对确认",
  user_abandoned: "已由你放弃后续发送",
  source_offline: "微信离线，等待恢复",
  source_identity_changed: "账号身份变化，等待重新识别",
  native_busy: "等待上一项原生任务安全结束",
  native_acceptance_required: "本机发送验收尚未完成",
  native_version_unsupported: "当前微信构建尚未适配",
  native_unavailable: "发送通道暂不可用",
};
const active = computed(() =>
  data.value?.items.some(
    (r) =>
      r.status === "queued" ||
      r.status === "running" ||
      r.status === "suspended" ||
      ["queued", "sending"].includes(r.delivery?.status ?? ""),
  ),
);
const failed = computed(() =>
  data.value?.items.find((r) =>
    ["failed", "conflicted", "cancelled"].includes(r.status),
  ),
);
const names: Record<string, string> = {
  queued: "排队中",
  running: "处理中",
  suspended: "等待实时回复完成",
  completed: "已纳入记忆",
  failed: "失败",
  conflicted: "记忆冲突",
  cancelled: "已取消",
  empty: "没有可处理消息",
};
let generation = 0;
let timer: ReturnType<typeof setTimeout> | undefined;
async function load() {
  const ticket = generation;
  try {
    const result = await api.aiRuns(
      props.accountId,
      props.conversation.conversation_id,
    );
    if (ticket === generation) data.value = result;
    const status = await api.sendCapability(props.accountId).catch(() => null);
    if (ticket === generation) capability.value = status;
  } catch (cause) {
    if (ticket === generation) error.value = settingsError(cause);
  }
  if (ticket === generation && active.value) {
    clearTimeout(timer);
    timer = setTimeout(load, 1500);
  }
}
watch(
  () => [props.accountId, props.conversation.conversation_id],
  () => {
    generation++;
    data.value = null;
    capability.value = null;
    error.value = "";
    busy.value = false;
    clearTimeout(timer);
    void load();
  },
  { immediate: true },
);
async function start(retry = false) {
  if (
    !window.confirm(
      props.accountId +
        " · " +
        props.conversation.name +
        "\n处理待办消息，符合回复条件时将向此会话发送微信。确认继续？",
    )
  )
    return;
  const ticket = generation;
  busy.value = true;
  error.value = "";
  try {
    const id = crypto.randomUUID();
    if (retry && failed.value)
      await api.retryAi(
        props.accountId,
        props.conversation.conversation_id,
        failed.value.run_id,
        id,
      );
    else
      await api.startAi(
        props.accountId,
        props.conversation.conversation_id,
        id,
      );
    if (ticket === generation) await load();
  } catch (cause) {
    if (ticket === generation) error.value = settingsError(cause);
  } finally {
    if (ticket === generation) busy.value = false;
  }
}
async function deliver(
  runId: string,
  resolution?: "confirmed_sent" | "abandoned",
) {
  if (
    !window.confirm(
      props.accountId +
        " · " +
        props.conversation.name +
        "\n" +
        (resolution
          ? "确认已核对微信发送结果并结束处理？"
          : "仅重发明确失败的部分，确认发送微信？"),
    )
  )
    return;
  const ticket = generation;
  busy.value = true;
  error.value = "";
  try {
    if (resolution)
      await api.resolveDelivery(
        props.accountId,
        props.conversation.conversation_id,
        runId,
        resolution,
      );
    else
      await api.retryDelivery(
        props.accountId,
        props.conversation.conversation_id,
        runId,
      );
    if (ticket === generation) await load();
  } catch (cause) {
    if (ticket === generation) error.value = settingsError(cause);
  } finally {
    if (ticket === generation) busy.value = false;
  }
}
const unsubscribe = onChange((event) => {
  if (event.account_id && event.account_id !== props.accountId) return;
  if (
    event.conversation_ids?.length &&
    !event.conversation_ids.includes(props.conversation.conversation_id)
  )
    return;
  if (
    event.type === "resync" ||
    event.resources?.some((r) =>
      [
        "ai_runs",
        "messages",
        "conversation_preferences",
        "api_profiles",
      ].includes(r),
    )
  )
    void load();
});
onBeforeUnmount(() => {
  generation++;
  unsubscribe();
  clearTimeout(timer);
});
</script>
<template>
  <details class="ai-runs" :open="conversation.ai_enabled || undefined">
    <summary>AI 工作台 · {{ data?.pending_count ?? 0 }} 条待处理</summary>
    <div class="editor-actions">
      <ElButton
        :disabled="
          busy || active || !conversation.ai_enabled || !data?.pending_count
        "
        :loading="busy"
        @click="start()"
        >处理未处理消息</ElButton
      >
      <ElButton
        v-if="data?.paused && failed"
        :disabled="busy || active || !conversation.ai_enabled"
        @click="start(true)"
        >重试并恢复自动处理</ElButton
      >
      <span v-if="active" role="status">AI 消息处理中。</span>
      <span v-else-if="!conversation.ai_enabled">开启会话 AI 后可处理。</span>
    </div>
    <p class="settings-note">
      待处理总数包含历史消息，不等于自动回复触发计数。群聊点击处理后每批最多 100
      条，连续补记忆，新 @ 优先，不发送历史回复。
    </p>
    <p
      v-if="conversation.ai_enabled && capability && !capability.ready"
      role="status"
      class="conversation-alert"
    >
      {{ capability.message }}
    </p>
    <p v-if="error" class="conversation-alert" role="alert">{{ error }}</p>
    <p v-if="data?.paused" class="conversation-alert">
      自动处理已暂停。{{ failed?.message }}
    </p>
    <div class="ai-results">
      <details
        v-for="(run, index) in data?.items"
        :key="run.run_id"
        :open="index === 0 || undefined"
      >
        <summary>
          {{ names[run.status] }} ·
          {{
            run.processing_type === "memory_backfill"
              ? "记忆补齐批次"
              : run.historical
                ? "历史初始化批次"
                : "增量批次"
          }}
          · {{ run.message_count }} 条 ·
          {{ new Date(run.started_at).toLocaleString("zh-CN") }}
        </summary>
        <p v-if="run.message">{{ run.message }}</p>
        <p v-if="run.profile_name" class="settings-note">
          执行 Agent：{{ run.profile_name }}
        </p>
        <p class="settings-note">
          已请求 {{ run.attempt_count }} 次 · 额外重试
          {{ run.retry_count ?? 0 }}/{{ run.max_retries }} 次<span
            v-if="run.next_retry_at"
          >
            · 下次重试：{{
              new Date(run.next_retry_at * 1000).toLocaleString("zh-CN")
            }}</span
          >
        </p>
        <ul v-if="run.profile_attempts?.length" aria-label="Agent 调用记录">
          <li v-for="attempt in run.profile_attempts" :key="attempt.attempt">
            第 {{ attempt.attempt }} 次 · {{ attempt.profile_name }} ·
            {{
              attempt.status === "completed"
                ? "成功"
                : attempt.status === "running"
                  ? "请求中"
                  : attempt.status === "interrupted"
                    ? "已中断"
                    : "失败"
            }}
            <span v-if="attempt.error">（{{ attempt.error }}）</span>
          </li>
        </ul>
        <AiProcessingDetails
          :processing-type="run.processing_type"
          :timings="run.timings_ms"
          :role-card-change="run.role_card_change"
        />
        <p
          v-if="
            run.voice_phase === 'preparing' &&
            ['running', 'queued'].includes(run.status)
          "
          role="status"
        >
          正在准备语音，完成后按顺序发送…
        </p>
        <p v-if="run.round_id" class="settings-note">
          {{
            run.trigger_reason === "manual"
              ? "手动补记忆"
              : run.trigger_reason === "mention"
                ? "@ 触发"
                : "累计条数触发"
          }}
          · 第 {{ run.batch_index }} 批 · 已处理
          {{ run.round_completed_count }}/{{ run.round_message_count }} 条 ·
          {{ run.round_final ? "本轮记忆已完成" : "本轮仍有待处理记忆" }}
          <span v-if="run.chose_silence"> · AI 选择不发言</span>
        </p>
        <div v-if="run.reply_parts?.length" class="reply-parts">
          <div
            v-for="part in run.reply_parts"
            :key="part.index"
            class="reply-part"
          >
            <small
              >第 {{ part.index + 1 }} 条 ·
              {{
                deliveryNames[
                  run.delivery?.parts?.find((p) => p.index === part.index)
                    ?.status ?? "not_required"
                ]
              }}</small
            >
            <small v-if="part.fallback_reason"
              >语音未能生成，已改用相同文字。</small
            >
            <p v-if="part.kind === 'text'" class="ai-reply">{{ part.text }}</p>
            <template v-else-if="part.kind === 'voice'">
              <small
                >AI 合成语音 ·
                {{ ((part.audio?.duration_ms || 0) / 1000).toFixed(1) }}
                秒</small
              >
              <AudioPreview
                :identity="`${run.run_id}:${part.index}`"
                :fetcher="mediaFetcher(run.run_id, part.index)"
              />
              <p class="ai-reply">{{ part.text }}</p>
            </template>
            <template v-else
              ><span
                >{{ part.kind === "sticker" ? "表情" : "图片" }} ·
                {{ part.name }}</span
              >
              <MediaPreview
                :identity="`${run.run_id}:${part.index}`"
                :label="part.name || '回复图片'"
                :fetcher="mediaFetcher(run.run_id, part.index)"
              />
            </template>
          </div>
        </div>
        <p v-else-if="run.reply" class="ai-reply">{{ run.reply }}</p>
        <small v-if="run.status === 'completed'"
          >记忆版本 {{ run.memory_revision }} ·
          {{ deliveryNames[run.delivery?.status ?? "not_required"] }}
          <template v-if="run.delivery?.total_parts">
            · {{ run.delivery.sent_parts }}/{{
              run.delivery.total_parts
            }}
            段</template
          ></small
        >
        <div v-if="run.delivery?.status === 'failed'" class="editor-actions">
          <ElButton
            :disabled="busy || !conversation.ai_enabled"
            @click="deliver(run.run_id)"
            >重试发送原回复</ElButton
          >
        </div>
        <div
          v-if="run.delivery?.status === 'unknown'"
          class="conversation-alert"
        >
          <template
            v-if="
              run.delivery.parts?.some(
                (part) => part.code === 'send_unknown_isolated',
              )
            "
          >
            该回复结果仍不确定，已保留记录且不会重发。发送通道恢复后，新消息可继续自动回复。
          </template>
          <template v-else>
            该回复可能已发出，不会自动重发。正在等待发送通道空闲，随后自动恢复新消息处理。
          </template>
          <div class="editor-actions">
            <ElButton
              :disabled="busy"
              @click="deliver(run.run_id, 'confirmed_sent')"
              >已核对：不确定的段已发出</ElButton
            >
            <ElButton :disabled="busy" @click="deliver(run.run_id, 'abandoned')"
              >放弃本条后续发送并继续</ElButton
            >
          </div>
        </div>
        <ul v-if="run.delivery && run.delivery.total_parts > 0">
          <li v-for="part in run.delivery.parts" :key="part.index">
            第 {{ part.index + 1 }} 段：{{ deliveryNames[part.status] }}
            <span v-if="part.code && deliveryReasons[part.code]">
              · {{ deliveryReasons[part.code] }}</span
            >
            <span v-if="part.archive_message_id"> · 已回读聊天记录</span>
            <span v-if="part.confirmation === 'user'"> · 手动确认</span>
          </li>
        </ul>
      </details>
    </div>
  </details>
</template>

<style scoped>
.reply-parts {
  display: grid;
  gap: 12px;
  margin-block: 16px;
}
.reply-part {
  display: grid;
  gap: 6px;
  padding: 12px;
  border: 1px solid #e3e9f1;
  border-radius: 10px;
}
.reply-part .media-preview {
  max-width: 300px;
}
</style>
