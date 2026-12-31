import { createRouter, createWebHistory } from "vue-router";
import AccountsPage from "./views/AccountsPage.vue";
import WorkspacePage from "./views/WorkspacePage.vue";
import LoginPage from "./views/LoginPage.vue";
import NotificationSettingsPage from "./views/NotificationSettingsPage.vue";
import UpdatesPage from "./views/UpdatesPage.vue";
import { authState, ensureSession, safeReturn } from "./auth";

export const router = createRouter({
  history: createWebHistory(),
  scrollBehavior: () => ({ top: 0 }),
  routes: [
    { path: "/login", component: LoginPage },
    { path: "/", redirect: "/home" },
    { path: "/home", component: () => import("./views/HomePage.vue") },
    { path: "/agents", component: () => import("./views/AgentsPage.vue") },
    {
      path: "/role-cards",
      component: () => import("./components/RoleCardsPanel.vue"),
    },
    {
      path: "/stickers",
      component: () => import("./components/StickersPanel.vue"),
    },
    { path: "/accounts", component: AccountsPage },
    { path: "/settings/notifications", component: NotificationSettingsPage },
    { path: "/settings/updates", component: UpdatesPage },
    {
      path: "/workspace/:accountId/:section(overview|conversations|role-cards|agents|stickers|settings|logs)?",
      component: WorkspacePage,
    },
    { path: "/:pathMatch(.*)*", redirect: "/accounts" },
  ],
});

router.beforeEach(async (to) => {
  try {
    await ensureSession();
  } catch {
    /* Login page offers a retry. */
  }
  if (!authState.authenticated && to.path !== "/login")
    return { path: "/login", query: { next: safeReturn(to.fullPath) } };
  if (authState.authenticated && to.path === "/login")
    return safeReturn(to.query.next);
});
