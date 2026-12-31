<script setup lang="ts">
import { computed, nextTick, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";
import ConversationsPanel from "../components/ConversationsPanel.vue";
import ConversationSettingsPanel from "../components/ConversationSettingsPanel.vue";
import RoleCardsPanel from "../components/RoleCardsPanel.vue";
import AgentsPage from "./AgentsPage.vue";
import LogsPanel from "../components/LogsPanel.vue";
import StickersPanel from "../components/StickersPanel.vue";
import { useAccountsStore } from "../stores/accounts";
import { formatTime, reasonText } from "../reasons";
const route = useRoute();
const store = useAccountsStore();
const router = useRouter();
const content = ref<HTMLElement | null>(null);
async function resetScroll() {
  await nextTick();
  if (content.value) content.value.scrollTop = 0;
}
watch(() => route.fullPath, resetScroll);
const account = computed(() =>
  store.accounts.find((item) => item.account_id === route.params.accountId),
);
const section = computed(() => route.params.section || "overview");
const entries = [
  { key: "overview", label: "账号概览", icon: "◫" },
  { key: "conversations", label: "会话", icon: "◌" },
  { key: "role-cards", label: "角色卡", icon: "▤" },
  { key: "agents", label: "Agent", icon: "◇" },
  { key: "stickers", label: "表情包", icon: "☺" },
  { key: "settings", label: "设置", icon: "⚙" },
  { key: "logs", label: "日志", icon: "▦" },
];
const title = computed(
  () => entries.find((item) => item.key === section.value)?.label ?? "账号概览",
);

watch(
  () => [store.initialized, store.scanning, account.value] as const,
  ([initialized, scanning, selected]) => {
    if (!initialized || scanning) return;
    if (!selected?.account_id) {
      store.select(null);
      store.notice = store.notice || "所选账号已失效，请重新选择。";
      void router.replace("/accounts");
    } else store.select(selected.account_id);
  },
  { immediate: true },
);
</script>

<template>
  <main class="workspace-page">
    <div class="workspace-layout">
      <div class="workspace-hub" v-if="account">
        <strong>{{ account.nickname || account.wxid }}</strong>
        <ElButton @click="router.push('/accounts')">切换账号</ElButton>
        <RouterLink
          v-for="entry in entries.filter((e) =>
            ['conversations', 'logs', 'settings', 'overview'].includes(e.key),
          )"
          :key="entry.key"
          :to="'/workspace/' + account.account_id + '/' + entry.key"
          >{{ entry.label }}</RouterLink
        >
        <RouterLink
          v-if="route.query.conversation"
          :to="{
            path: '/home',
            query: {
              selected: route.query.conversation,
              offset: route.query.offset,
            },
          }"
          >返回总览</RouterLink
        >
      </div>
      <div
        v-if="!store.initialized || (store.scanning && !store.accounts.length)"
        class="workspace-content scan-state"
        role="status"
      >
        <div class="scan-orbit">
          <img src="/favicon.svg" width="42" height="42" alt="" />
        </div>
        <h3>正在重新确认所选账号</h3>
        <p>正在读取本机微信信息，请稍候。</p>
      </div>
      <section
        v-else-if="account"
        ref="content"
        class="workspace-content"
        :aria-label="title"
      >
        <StickersPanel v-if="section === 'stickers'" />
        <template v-else-if="section === 'overview'"
          ><p class="intro-copy">查看当前账号资料与本机客户端实例。</p>
          <div class="detail-grid">
            <div>
              <span>微信昵称</span
              ><strong>{{ account.nickname || "暂未取得" }}</strong>
            </div>
            <div>
              <span>微信号</span
              ><strong>{{ account.wechat_id || "未设置或未取得" }}</strong>
            </div>
            <div>
              <span>wxid</span><strong class="mono">{{ account.wxid }}</strong>
            </div>
            <div>
              <span>最近识别</span
              ><strong>{{ formatTime(store.snapshot?.scanned_at) }}</strong>
            </div>
            <div>
              <span>微信状态</span>
              <strong>{{
                account.source_state === "online"
                  ? "在线"
                  : account.source_state === "offline"
                    ? "离线，历史仍可查看"
                    : "正在确认，历史仍可查看"
              }}</strong>
            </div>
            <div>
              <span>最近同步</span
              ><strong>{{ formatTime(account.last_synced_at) }}</strong>
            </div>
            <div>
              <span>监控起始时间</span
              ><strong>{{ formatTime(account.monitoring_started_at) }}</strong>
            </div>
            <div>
              <span>后台同步</span>
              <strong>{{
                account.sync_issues?.length
                  ? "部分来源等待重试"
                  : account.sync_pending
                    ? "正在建立基线或补齐增量"
                    : account.source_state === "online"
                      ? "每十秒检查变化"
                      : "等待微信上线"
              }}</strong>
            </div>
          </div>
          <p v-if="account.reason" class="reason-copy">
            {{ reasonText(account.reason) }}
          </p>
          <h3 class="instances-heading">
            客户端实例
            <span class="count-badge">{{
              account.instances?.length ?? 0
            }}</span>
          </h3>
          <ElTable :data="account.instances ?? []" class="instances-table"
            ><ElTableColumn prop="pid" label="进程 PID" /><ElTableColumn
              prop="session_id"
              label="Windows 会话" /><ElTableColumn
              prop="version"
              label="微信版本"
          /></ElTable>
          <div class="workspace-note">
            在会话页面查看消息摘要，在设置中调整当前账号的过滤规则。
          </div></template
        >
        <ConversationsPanel
          v-else-if="section === 'conversations' && account.account_id"
          :account-id="account.account_id"
          :target="String(route.query.conversation || '')"
          :account-name="account.nickname || account.wxid || undefined"
        />
        <RoleCardsPanel v-else-if="section === 'role-cards'" />
        <AgentsPage v-else-if="section === 'agents'" />
        <LogsPanel
          v-else-if="section === 'logs' && account.account_id"
          :account-id="account.account_id"
        />
        <ConversationSettingsPanel
          v-else-if="section === 'settings' && account.account_id"
          :account-id="account.account_id"
        />
        <div v-else class="placeholder-state">
          <div class="placeholder-icon" aria-hidden="true">
            {{ entries.find((item) => item.key === section)?.icon }}
          </div>
          <h3>功能待接入</h3>
          <p>{{ title }}将围绕当前账号展开，工作空间已准备就绪。</p>
          <ElButton
            @click="router.push(`/workspace/${account.account_id}/overview`)"
            >返回账号概览</ElButton
          >
        </div>
      </section>
    </div>
  </main>
</template>
