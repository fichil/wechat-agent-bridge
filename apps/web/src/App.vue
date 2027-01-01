<script setup lang="ts">
import { computed, watch } from "vue";
import { useRoute } from "vue-router";
import AdminMenu from "./components/AdminMenu.vue";
import { useAccountsStore } from "./stores/accounts";
import { authState } from "./auth";
const accounts = useAccountsStore();
const route = useRoute();
function scrollCurrent() {
  document.querySelector(".bridge-view")?.scrollTo({ top: 0 });
  window.scrollTo({ top: 0 });
}
watch(() => route.path, scrollCurrent);
const current = computed(
  () =>
    route.params.accountId ||
    accounts.selectedId ||
    accounts.accounts.find((a) => a.account_id)?.account_id,
);
const links = computed(
  () =>
    [
      ["/home", "微信会话", "M3 4h18v13H9l-6 4z M8 9h8 M8 13h5"],
      [
        current.value ? "/workspace/" + current.value + "/logs" : "/accounts",
        "运行日志",
        "M3 12h4l3-8 5 16 3-8h3",
      ],
      [
        "/agents",
        "全局 Agent",
        "M4 7h16v13H4z M12 3v4 M9 12v2 M15 12v2 M2 11v5 M22 11v5",
      ],
      [
        "/role-cards",
        "角色卡",
        "M3 4h18v16H3z M6 16q3-6 6 0 M15 9h3 M15 13h3 M11 9a2 2 0 1 1-4 0 2 2 0 0 1 4 0",
      ],
      [
        "/stickers",
        "表情库",
        "M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0 M9 9v1 M15 9v1 M8 14q4 5 8 0",
      ],
      [
        "/settings/notifications",
        "系统设置",
        "M5 10a7 7 0 0 1 14 0v4l2 3H3l2-3z M10 20h4",
      ],
      [
        "/accounts",
        "微信账号",
        "M16 7a4 4 0 1 1-8 0 4 4 0 0 1 8 0 M4 21q0-7 8-7t8 7",
      ],
    ] as const,
);
watch(
  () => authState.authenticated,
  (loggedIn) => {
    if (loggedIn) void accounts.initialize();
  },
  { immediate: true },
);
</script>

<template>
  <div v-if="authState.authenticated" class="bridge-desk">
    <aside class="bridge-rail">
      <RouterLink to="/home" class="bridge-logo"
        ><img src="/favicon.svg" alt="" width="34" /><strong
          >微信工作台</strong
        ></RouterLink
      >
      <nav aria-label="工作台导航">
        <RouterLink
          v-for="[url, label, icon] in links"
          :key="label"
          :to="url"
          @click="route.path === url && scrollCurrent()"
          :class="{
            here:
              (route.path === url && (current || label !== '运行日志')) ||
              (label === '系统设置' && route.path.startsWith('/settings/')) ||
              (label === '微信会话' &&
                route.params.section === 'conversations'),
          }"
        >
          <svg
            viewBox="0 0 24 24"
            width="19"
            height="19"
            stroke="currentColor"
            stroke-width="1.7"
            stroke-linecap="round"
            stroke-linejoin="round"
            fill="none"
            aria-hidden="true"
          >
            <path :d="icon" />
          </svg>
          {{ label }}
        </RouterLink>
      </nav>
      <AdminMenu />
    </aside>
    <div class="bridge-body">
      <div
        class="bridge-view"
        :class="{ home: route.path === '/home' }"
        :aria-label="
          route.path === '/role-cards'
            ? '角色卡'
            : route.path === '/home' || route.params.section === 'conversations'
              ? '会话'
              : undefined
        "
      >
        <nav v-if="route.path.startsWith('/settings/')" class="settings-tabs">
          <RouterLink to="/settings/notifications">消息通知</RouterLink>
          <RouterLink to="/settings/updates">程序更新</RouterLink>
          <RouterLink v-if="current" :to="'/workspace/' + current + '/settings'"
            >会话过滤与提示词</RouterLink
          >
        </nav>
        <RouterView />
      </div>
    </div>
  </div>
  <RouterView v-else />
</template>
