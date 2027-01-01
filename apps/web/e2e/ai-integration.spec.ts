import { test, expect, type Page } from "@playwright/test";
import { blankCard } from "../src/role-cards";
import { readFileSync } from "node:fs";

let ids: { account_id: string; conversation_id: string }[];
const service = "http://127.0.0.1:18783";

test("sticker library uploads, previews, protects revisions and retains mixed reply snapshots", async ({
  page,
}) => {
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto(`/workspace/${ids[0]!.account_id}/stickers`);
  await expect(page.locator(".sticker-card")).toHaveCount(27);
  await expect(page.locator(".sticker-card img").first()).toBeVisible();
  await page.getByRole("button", { name: "上传表情包", exact: true }).click();
  await page.getByLabel("名称", { exact: true }).fill("合成媒体测试");
  await page.getByLabel("使用场景", { exact: true }).fill("合成高兴场景");
  const assets = JSON.parse(
    readFileSync("../../backend/assets/dsh-pet/manifest.json", "utf8"),
  );
  await page
    .locator("input[type=file]")
    .setInputFiles("../../backend/assets/dsh-pet/" + assets.items[0].file);
  await page.getByRole("button", { name: "保存表情包", exact: true }).click();
  await expect(page.getByRole("status")).toContainText("表情包已保存");
  const asset = (await post(page, "stickers/query")).items.find(
    (x: { name: string }) => x.name === "合成媒体测试",
  );
  expect(asset.media.mime_type).toBe("image/gif");
  await page.getByLabel("名称", { exact: true }).fill("未保存的草稿");
  await post(page, "stickers/update", {
    asset_id: asset.asset_id,
    expected_revision: 1,
    name: "其他页面改名",
    description: "合成高兴场景",
    enabled: true,
  });
  await expect(page.getByText(/此素材已在其他页面修改/)).toBeVisible();
  await page.getByRole("button", { name: "保存表情包", exact: true }).click();
  await expect(page.getByLabel("名称", { exact: true })).toHaveValue(
    "未保存的草稿",
  );
  await page.getByRole("link", { name: "全局 Agent", exact: true }).click();
  await page.getByRole("button", { name: "放弃修改", exact: true }).click();
  await addApi(page, "媒体测试连接");
  const card = blankCard();
  card.data.name = "媒体测试角色";
  await post(page, "role-cards/create", { card });
  await post(page, "conversation-preferences/update", {
    ...ids[0]!,
    expected_revision: 0,
    ai_enabled: true,
  });
  await fixturePost(page, service + "/test/reply", {
    data: {
      reply:
        "第一行\n普通换行\n[[SPLIT]]\n[[STICKER:" +
        asset.asset_id +
        "]]\n[[SPLIT]]\n末条",
    },
  });
  await fixturePost(page, service + "/test/message", { data: { index: 1 } });
  await page.goto(`/workspace/${ids[0]!.account_id}/logs`);
  await page
    .getByLabel("会话", { exact: true })
    .selectOption(ids[0]!.conversation_id);
  await page
    .getByRole("button", { name: "处理未处理消息", exact: true })
    .click();
  await expect(page.locator(".reply-part")).toHaveCount(3);
  await expect(page.locator(".reply-part").nth(0)).toContainText(
    "第一行\n普通换行",
  );
  // Stage timings can place the lazy media preview below the initial viewport.
  await page.locator(".reply-part").nth(1).scrollIntoViewIfNeeded();
  await expect(page.locator(".reply-part").nth(1).locator("img")).toBeVisible();
  await post(page, "stickers/delete", {
    asset_id: asset.asset_id,
    expected_revision: 2,
  });
  await page.reload();
  await page
    .getByLabel("会话", { exact: true })
    .selectOption(ids[0]!.conversation_id);
  await page.locator(".reply-part").nth(1).scrollIntoViewIfNeeded();
  await expect(page.locator(".reply-part").nth(1).locator("img")).toBeVisible();
  await expect(page.locator(".reply-part").nth(2)).toContainText("等待发送");
  await page.locator(".reply-parts").scrollIntoViewIfNeeded();
  await page.screenshot({
    path:
      (process.env.BRIDGE_TEST_OUTPUT || "../../.local") +
      "/media-acceptance/mixed-desktop.png",
    fullPage: true,
  });
  await page.setViewportSize({ width: 390, height: 844 });
  // Status polling may replace the card while the viewport is being resized.
  await expect(async () => {
    await page.locator(".reply-part").nth(1).scrollIntoViewIfNeeded();
  }).toPass({ timeout: 3000 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= window.innerWidth,
    ),
  ).toBeTruthy();
  await page.screenshot({
    path:
      (process.env.BRIDGE_TEST_OUTPUT || "../../.local") +
      "/media-acceptance/mixed-mobile.png",
    fullPage: true,
  });
  await page.goto(`/workspace/${ids[0]!.account_id}/stickers`);
  await expect(page.locator(".sticker-card")).toHaveCount(27);
  await page.screenshot({
    path:
      (process.env.BRIDGE_TEST_OUTPUT || "../../.local") +
      "/media-acceptance/stickers-mobile.png",
    fullPage: true,
  });
});
let requestHeaders: Record<string, string>;

test("voice settings, audition and generated reply playback", async ({
  page,
}) => {
  await page.goto(`/workspace/${ids[0]!.account_id}/agents`);
  await addApi(page, "语音连接", "openai", "gpt-4o-mini-tts");
  const profile = (await post(page, "api-profiles/query")).items[0];
  expect(profile.verification.speech.status).toBe("supported");
  const card = blankCard();
  card.data.name = "语音角色";
  const role = await post(page, "role-cards/create", { card });
  await page.getByRole("link", { name: "角色卡", exact: true }).click();
  await page.locator(".role-list-item").filter({ hasText: "语音角色" }).click();
  await page.getByLabel("语音连接 音色", { exact: true }).fill("marin");
  const style = "清亮自然的女声。\n短句利落，认真时温柔克制。";
  const sample = "才不是大肥鱼，是小鲸鱼。";
  await page.getByLabel("语音连接 说话风格", { exact: true }).fill(style);
  await page.getByLabel("试听文案", { exact: true }).fill(sample);
  await page.getByRole("button", { name: "试听音色", exact: true }).click();
  await expect(page.getByLabel("角色音色试听")).toBeVisible();
  await expect
    .poll(() =>
      page
        .getByLabel("角色音色试听")
        .evaluate((node: HTMLAudioElement) => node.readyState),
    )
    .toBeGreaterThan(0);
  await page.getByRole("button", { name: "保存角色卡", exact: true }).click();
  await expect
    .poll(
      async () =>
        (await post(page, "role-cards/get", { card_code: role.card_code })).card
          .data.extensions.wechat_agent_bridge?.voices?.[profile.profile_id],
    )
    .toBe("marin");
  expect(
    (await post(page, "role-cards/get", { card_code: role.card_code })).card
      .data.extensions.wechat_agent_bridge.voice_instructions[
      profile.profile_id
    ],
  ).toBe(style);
  await expect(page.getByLabel("试听文案", { exact: true })).toHaveValue("");
  await post(page, "conversation-preferences/update", {
    ...ids[0]!,
    expected_revision: 0,
    ai_enabled: true,
  });
  await fixturePost(page, service + "/test/reply", {
    data: {
      reply:
        "前文\n[[SPLIT]]\n[[VOICE]]\n你好，这是角色语音。\n[[SPLIT]]\n后文",
    },
  });
  await fixturePost(page, service + "/test/message", { data: { index: 1 } });
  await page.goto(`/workspace/${ids[0]!.account_id}/logs`);
  await page
    .getByLabel("会话", { exact: true })
    .selectOption(ids[0]!.conversation_id);
  await page
    .getByRole("button", { name: "处理未处理消息", exact: true })
    .click();
  await expect(page.locator(".reply-part")).toHaveCount(3);
  await page.getByRole("button", { name: "加载语音", exact: true }).click();
  await expect(page.getByLabel("AI 合成语音")).toBeVisible();
  await expect
    .poll(() =>
      page
        .getByLabel("AI 合成语音")
        .evaluate((node: HTMLAudioElement) => node.readyState),
    )
    .toBeGreaterThan(0);
  await expect(page.locator(".reply-part").nth(1)).toContainText(
    "你好，这是角色语音。",
  );
  const speechCalls = await (
    await fixturePost(page, service + "/test/speech-calls", { data: {} })
  ).json();
  expect(speechCalls).toEqual([
    {
      profile_id: profile.profile_id,
      voice: "marin",
      text: sample,
      instructions: style,
    },
    {
      profile_id: profile.profile_id,
      voice: "marin",
      text: "你好，这是角色语音。",
      instructions: style,
    },
  ]);
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBeTruthy();
});

test("independent child voice config, preview and generated reply use the same role settings", async ({
  page,
}, testInfo) => {
  await page.goto(`/workspace/${ids[0]!.account_id}/agents`);
  await addApi(page, "独立语音的聊天连接");
  const card = blankCard();
  card.data.name = "小鲸鱼童声";
  const role = await post(page, "role-cards/create", { card });
  await page.getByRole("button", { name: "配置 阿里云百炼" }).click();
  await page
    .getByLabel("百炼工作空间 ID", { exact: true })
    .fill("test-workspace");
  await page
    .getByLabel("百炼 API Key", { exact: true })
    .fill("synthetic-bailian-key");
  await page.getByRole("button", { name: "测试并保存", exact: true }).click();
  await expect(
    page.getByText("百炼语音测试通过，配置已保存", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "配置 阿里云百炼" }).click();
  await expect(page.getByLabel("百炼 API Key", { exact: true })).toHaveValue(
    "",
  );
  await page.getByRole("button", { name: "取消", exact: true }).click();
  await page.getByRole("link", { name: "角色卡", exact: true }).click();
  await page
    .locator(".role-list-item")
    .filter({ hasText: "小鲸鱼童声" })
    .click();
  await page.getByLabel("百炼音色", { exact: true }).fill("longhuhu_v3");
  const instructions = "你说话的角色是傲娇公主，你说话的情感是neutral。";
  const text = "才不是大肥鱼，是小鲸鱼。";
  await page.getByLabel("百炼说话风格", { exact: true }).fill(instructions);
  await page.getByLabel("试听文案", { exact: true }).fill(text);
  await page.getByRole("button", { name: "试听百炼音色", exact: true }).click();
  await expect(page.getByLabel("角色音色试听")).toBeVisible();
  await page.getByRole("button", { name: "保存角色卡", exact: true }).click();
  await expect
    .poll(
      async () =>
        (await post(page, "role-cards/get", { card_code: role.card_code })).card
          .data.extensions.wechat_agent_bridge?.voice_service,
    )
    .toEqual({ service_id: "bailian", voice: "longhuhu_v3", instructions });
  expect((await post(page, "api-profiles/query")).items).toHaveLength(1);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByLabel("百炼音色", { exact: true }).scrollIntoViewIfNeeded();
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBeTruthy();
  await page.screenshot({
    path: testInfo.outputPath("child-voice-settings-mobile.png"),
    fullPage: true,
  });
  await post(page, "conversation-preferences/update", {
    ...ids[0]!,
    expected_revision: 0,
    ai_enabled: true,
  });
  await fixturePost(page, service + "/test/reply", {
    data: { reply: "[[VOICE]]\n" + text },
  });
  await fixturePost(page, service + "/test/message", { data: { index: 1 } });
  await page.goto(`/workspace/${ids[0]!.account_id}/logs`);
  await page
    .getByLabel("会话", { exact: true })
    .selectOption(ids[0]!.conversation_id);
  await page
    .getByRole("button", { name: "处理未处理消息", exact: true })
    .click();
  await expect(page.locator(".reply-part")).toHaveCount(1);
  await page.getByRole("button", { name: "加载语音", exact: true }).click();
  await expect(page.getByLabel("AI 合成语音")).toBeVisible();
  const calls = await (
    await fixturePost(page, service + "/test/speech-calls", { data: {} })
  ).json();
  expect(calls).toEqual(
    [1, 2].map(() => ({
      profile_id: "speech-service:bailian",
      voice: "longhuhu_v3",
      text,
      instructions,
    })),
  );
});

test("AI role edits create and reuse a local card while preserving open drafts", async ({
  page,
  context,
}) => {
  const card = blankCard();
  card.data.name = "小鲸鱼";
  const source = await post(page, "role-cards/create", { card });
  await page.goto(`/workspace/${ids[0]!.account_id}/agents`);
  await addApi(page, "角色演进连接");
  await post(page, "conversation-preferences/update", {
    ...ids[0]!,
    expected_revision: 0,
    ai_enabled: true,
  });
  const preferencesPage = await context.newPage();
  await preferencesPage.goto(`/workspace/${ids[0]!.account_id}/conversations`);
  await preferencesPage
    .getByRole("button", { name: "会话设置：合成联系人", exact: true })
    .click();
  const draftPage = await context.newPage();
  await draftPage.goto(`/workspace/${ids[0]!.account_id}/conversations`);
  await draftPage
    .getByRole("button", { name: "会话设置：合成联系人", exact: true })
    .click();
  await draftPage.getByLabel(/记忆 可随时编辑/).fill("保留人工草稿");
  await fixturePost(page, service + "/test/reply", {
    data: {
      reply: "本轮正常回复",
      role_card_update: JSON.stringify({ personality: "熟悉后的温和语气" }),
    },
  });
  await fixturePost(page, service + "/test/message", { data: { index: 1 } });
  await page.goto(`/workspace/${ids[0]!.account_id}/logs`);
  await page
    .getByLabel("会话", { exact: true })
    .selectOption(ids[0]!.conversation_id);
  await page
    .getByRole("button", { name: "处理未处理消息", exact: true })
    .click();
  await expect(page.getByLabel("角色卡修改结果").first()).toContainText(
    "已创建并绑定角色卡",
  );
  await expect(page.getByLabel("角色卡修改结果").first()).toContainText(
    "小鲸鱼 - 合成联系人",
  );
  const first = await post(page, "conversation-preferences/query", ids[0]!);
  expect(first.role_card_code).not.toBe(source.card_code);
  await expect(preferencesPage.locator(".role-select").first()).toContainText(
    "小鲸鱼 - 合成联系人",
  );
  await expect(draftPage.getByLabel(/记忆 可随时编辑/)).toHaveValue(
    "保留人工草稿",
  );
  await expect(draftPage.getByText(/设置已在其他位置变更/)).toBeVisible();
  await expect
    .poll(
      async () =>
        (await post(page, "ai-runs/list", ids[0]!)).items[0].delivery.status,
    )
    .toBe("sent");
  await fixturePost(page, service + "/test/reply", {
    data: {
      reply: "后续回复",
      role_card_update: JSON.stringify({ personality: "更自然的亲近语气" }),
    },
  });
  await fixturePost(page, service + "/test/message", { data: { index: 2 } });
  await page
    .getByRole("button", { name: "处理未处理消息", exact: true })
    .click();
  await expect(page.getByLabel("角色卡修改结果").first()).toContainText(
    "已更新角色卡",
  );
  const saved = await post(page, "role-cards/get", {
    card_code: first.role_card_code,
  });
  expect(saved.revision).toBe(2);
  expect((await post(page, "role-cards/query")).items).toHaveLength(2);
  expect(
    (await post(page, "role-cards/get", { card_code: source.card_code })).card,
  ).toEqual(card);
  expect(
    (await post(page, "conversation-preferences/query", ids[1]!))
      .role_card_code,
  ).toBeNull();
  await draftPage.close();
  await preferencesPage.close();
});

async function fixturePost(page: Page, url: string, options: { data: object }) {
  return page.request.post(url, { ...options, headers: requestHeaders });
}
test.beforeEach(async ({ context }) => {
  context.on("dialog", async (d) => {
    await d.accept();
  });
  const request = context.request;
  const login = await request.post(service + "/api/v1/auth/login", {
    headers: { Origin: "http://127.0.0.1:15183" },
    data: { username: "admin", password: "synthetic-test-password-2026" },
  });
  expect(login.ok()).toBeTruthy();
  requestHeaders = {
    Origin: "http://127.0.0.1:15183",
    "X-CSRF-Token": (await login.json()).csrf_token,
  };
  ids = await (
    await request.post(service + "/test/reset", {
      data: {},
      headers: requestHeaders,
    })
  ).json();
});
async function post(page: Page, path: string, data: object = {}) {
  const response = await fixturePost(page, service + "/api/v1/" + path, {
    data,
  });
  expect(response.ok()).toBeTruthy();
  return response.json();
}
async function addApi(
  page: Page,
  name: string,
  provider = "openai",
  speechModel = "",
) {
  await page
    .getByRole("button", { name: "＋ 新增 Agent", exact: true })
    .click();
  await page.getByLabel("配置名称 *", { exact: true }).fill(name);
  await page.getByLabel("服务商 *", { exact: true }).selectOption(provider);
  await page.getByLabel("模型名 *", { exact: true }).fill("synthetic-model");
  if (speechModel) {
    await page.getByText("语音接口与模型").click();
    await page.getByRole("textbox", { name: /^语音模型/ }).fill(speechModel);
  }
  await page
    .getByLabel("API 密钥 *", { exact: true })
    .fill("synthetic-browser-key");
  await page.getByRole("button", { name: "测试并新增", exact: true }).click();
  await expect(
    page.getByText("API 配置已保存，所有微信账号共用。", { exact: true }),
  ).toBeVisible();
  const policy = await post(page, "agents/query");
  const id = Object.keys(policy.names).find((k) => policy.names[k] === name)!;
  policy.agents[id] = { enabled: true, capabilities: ["text", "image", "tts"] };
  for (const cap of ["text", "image", "tts"]) {
    if (cap === "tts" && name === "独立语音的聊天连接") continue;
    policy.routes[cap] = policy.routes[cap].filter(
      (pid: string) => !["codex-cli", "vidu", "bailian"].includes(pid),
    );
    policy.routes[cap].push(id);
  }
  await post(page, "agents/update", {
    agents: policy.agents,
    routes: policy.routes,
    expected_revision: policy.revision,
  });
  await page.getByRole("button", { name: "重新读取", exact: true }).click();
}
async function toggle(page: Page) {
  await page
    .locator(".el-switch")
    .filter({
      has: page.getByRole("switch", {
        name: "合成联系人 AI 接入",
        exact: true,
      }),
    })
    .click();
}

test("Agent failure switches once for a merged batch and the next batch starts at the default API", async ({
  page,
}) => {
  await page.goto(`/workspace/${ids[0]!.account_id}/agents`);
  await addApi(page, "首选连接");
  await addApi(page, "备用连接", "anthropic");
  const card = blankCard();
  card.data.name = "自动切换测试角色";
  await post(page, "role-cards/create", { card });
  await post(page, "conversation-preferences/update", {
    ...ids[0]!,
    expected_revision: 0,
    ai_enabled: true,
    ai_max_retries: 0,
  });
  for (const index of [1, 2, 3])
    await fixturePost(page, service + "/test/message", { data: { index } });
  await fixturePost(page, service + "/test/fail-next", { data: {} });
  await page.goto(`/workspace/${ids[0]!.account_id}/logs`);
  await page
    .getByLabel("会话", { exact: true })
    .selectOption(ids[0]!.conversation_id);
  await page
    .getByRole("button", { name: "处理未处理消息", exact: true })
    .click();
  await expect
    .poll(
      async () =>
        (await post(page, "ai-runs/list", ids[0]!)).items[0]?.profile_name,
    )
    .toBe("备用连接");
  await fixturePost(page, service + "/test/ai-tick", { data: {} });
  await expect(page.locator(".ai-runs")).toContainText("执行 Agent：备用连接");
  await expect(page.getByLabel("Agent 调用记录")).toContainText(
    "首选连接 · 失败",
  );
  await expect(page.getByLabel("Agent 调用记录")).toContainText(
    "备用连接 · 成功",
  );
  await expect(page.locator(".ai-runs")).toContainText("已发送");
  await expect(
    page.locator(".ai-runs").getByLabel("回复阶段耗时").first(),
  ).toContainText("模型调用：");
  const first = (await post(page, "ai-runs/list", ids[0]!)).items[0];
  expect(first).toMatchObject({
    status: "completed",
    message_count: 3,
    attempt_count: 2,
    retry_count: 0,
  });
  expect(first.delivery.total_parts).toBe(1);
  const prefs = await post(page, "conversation-preferences/query", ids[0]!);
  expect(prefs.effective).toMatchObject({
    api_source: "default",
    api_profile_name: "首选连接",
    active_api_profile_name: "首选连接",
  });
  expect(prefs.memory_revision).toBe(1);
  await fixturePost(page, service + "/test/message", { data: { index: 4 } });
  await page
    .getByRole("button", { name: "处理未处理消息", exact: true })
    .click();
  await expect
    .poll(async () => (await post(page, "ai-runs/list", ids[0]!)).items[0])
    .toMatchObject({
      status: "completed",
      profile_name: "首选连接",
      profile_attempts: [{ profile_name: "首选连接", status: "completed" }],
      attempt_count: 1,
      message_count: 1,
    });
});

test("uncertain delivery requires a decision and failed delivery retries the existing reply", async ({
  page,
}) => {
  await page.goto(`/workspace/${ids[0]!.account_id}/agents`);
  await addApi(page, "发送测试连接");
  const card = blankCard();
  card.data.name = "发送测试角色";
  await post(page, "role-cards/create", { card });
  await post(page, "conversation-preferences/update", {
    ...ids[0]!,
    expected_revision: 0,
    ai_enabled: true,
  });
  await fixturePost(page, service + "/test/send-result", {
    data: { status: "unknown" },
  });
  await fixturePost(page, service + "/test/message", { data: { index: 1 } });
  await page.goto(`/workspace/${ids[0]!.account_id}/logs`);
  await page
    .getByLabel("会话", { exact: true })
    .selectOption(ids[0]!.conversation_id);
  await page
    .getByRole("button", { name: "处理未处理消息", exact: true })
    .click();
  await expect(
    page.getByRole("button", { name: "已核对：不确定的段已发出", exact: true }),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: "重试发送原回复", exact: true }),
  ).toHaveCount(0);
  await page
    .getByRole("button", { name: "已核对：不确定的段已发出", exact: true })
    .click();
  await expect(page.locator(".ai-runs")).toContainText("手动确认");
  await fixturePost(page, service + "/test/send-result", {
    data: { status: "failed" },
  });
  await fixturePost(page, service + "/test/message", { data: { index: 2 } });
  await page
    .getByRole("button", { name: "处理未处理消息", exact: true })
    .click();
  await expect(
    page.getByRole("button", { name: "重试发送原回复", exact: true }),
  ).toBeVisible();
  const before = await post(page, "ai-runs/list", ids[0]!);
  await fixturePost(page, service + "/test/send-result", {
    data: { status: "sent" },
  });
  await page
    .getByRole("button", { name: "重试发送原回复", exact: true })
    .click();
  await expect(
    page.getByRole("button", { name: "重试发送原回复", exact: true }),
  ).toHaveCount(0);
  await expect(page.locator(".ai-runs")).toContainText("已发送");
  const after = await post(page, "ai-runs/list", ids[0]!);
  expect(after.items.length).toBe(before.items.length);
});

test("interrupted result polling resumes the same API task", async ({
  page,
}) => {
  await page.goto(`/workspace/${ids[0]!.account_id}/agents`);
  await addApi(page, "查询恢复");
  await page.getByRole("button", { name: "配置 查询恢复" }).click();
  let calls = 0;
  await page.route("**/api/v1/api-profiles/update", async (route) => {
    calls++;
    await route.continue();
  });
  await page.route(
    "**/api/v1/api-profiles/tasks/query",
    (route) => route.abort(),
    { times: 1 },
  );
  await page.getByRole("button", { name: "测试连接", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "继续查询测试结果", exact: true }),
  ).toBeVisible();
  await expect(page.getByLabel("配置名称 *", { exact: true })).toBeDisabled();
  await page
    .getByRole("button", { name: "继续查询测试结果", exact: true })
    .click();
  await expect(
    page.locator(".save-notice").filter({ hasText: "文本与 JSON 测试通过" }),
  ).toBeVisible();
  expect(calls).toBe(1);
});

test("global instructions, history-only memory and live reply delivery", async ({
  page,
}) => {
  await page.goto(`/workspace/${ids[0]!.account_id}/settings`);
  await expect(
    page.getByRole("tab", { name: "会话过滤", exact: true }),
  ).toHaveAttribute("aria-selected", "true");
  await page.getByRole("tab", { name: "AI 提示词", exact: true }).click();
  await page
    .getByLabel("全局 AI 提示词", { exact: true })
    .fill("请回复 JSON，合并旧记忆、新消息和本次未发送回复。");
  await page.getByRole("tab", { name: "会话过滤", exact: true }).click();
  await expect(page.getByLabel("全局 AI 提示词", { exact: true })).toBeHidden();
  await page.getByRole("tab", { name: "AI 提示词", exact: true }).click();
  await expect(page.getByLabel("全局 AI 提示词", { exact: true })).toHaveValue(
    "请回复 JSON，合并旧记忆、新消息和本次未发送回复。",
  );
  await page
    .getByRole("button", { name: "保存 AI 提示词", exact: true })
    .click();
  await expect(
    page.getByText("AI 提示词已保存，之后的所有 AI 调用生效。", {
      exact: true,
    }),
  ).toBeVisible();
  await page.goto(`/workspace/${ids[1]!.account_id}/settings`);
  await page.getByRole("tab", { name: "AI 提示词", exact: true }).click();
  await expect(page.getByLabel("全局 AI 提示词", { exact: true })).toHaveValue(
    "请回复 JSON，合并旧记忆、新消息和本次未发送回复。",
  );
  const settings = await post(page, "ai-settings/query");
  await page
    .getByRole("button", { name: "恢复默认提示词", exact: true })
    .click();
  await expect(page.getByLabel("全局 AI 提示词", { exact: true })).toHaveValue(
    settings.default_instructions,
  );
  await page
    .getByRole("button", { name: "保存 AI 提示词", exact: true })
    .click();
  await expect(
    page.getByText("AI 提示词已保存，之后的所有 AI 调用生效。", {
      exact: true,
    }),
  ).toBeVisible();
  await page.goto(`/workspace/${ids[0]!.account_id}/agents`);
  await addApi(page, "生成连接");
  await page.getByRole("button", { name: "配置 生成连接" }).click();
  await page.getByRole("button", { name: "测试连接", exact: true }).click();
  await expect(
    page.locator(".save-notice").filter({ hasText: "文本与 JSON 测试通过" }),
  ).toBeVisible();
  await page.getByLabel("模型名 *", { exact: true }).fill("invalid-model");
  await expect(
    page.getByRole("button", { name: "测试连接", exact: true }),
  ).toBeEnabled();
  await page.getByRole("button", { name: "测试并保存", exact: true }).click();
  await expect(
    page.getByRole("alert").filter({ hasText: "认证失败" }),
  ).toBeVisible();
  expect((await post(page, "api-profiles/query")).items[0].model).toBe(
    "synthetic-model",
  );
  await page.getByLabel("模型名 *", { exact: true }).fill("synthetic-model");
  const role = blankCard();
  role.data.name = "合成角色";
  await post(page, "role-cards/create", { card: role });
  await fixturePost(page, service + "/test/message", {
    data: { index: 1, content: { text: "记住周五开会" } },
  });
  await page.goto(`/workspace/${ids[0]!.account_id}/conversations`);
  await toggle(page);
  await page
    .getByRole("button", { name: /合成联系人/ })
    .first()
    .click();
  await expect(
    page.locator(".ai-runs,.ai-message-state,.ai-reply"),
  ).toHaveCount(0);
  await page.getByRole("link", { name: "日志", exact: true }).click();
  await page
    .getByLabel("会话", { exact: true })
    .selectOption(ids[0]!.conversation_id);
  await page
    .getByRole("button", { name: "处理未处理消息", exact: true })
    .click();
  await expect(page.locator(".ai-runs")).toContainText("无需发送");
  await expect(page.locator(".ai-reply")).toHaveCount(0);
  const pref = await post(page, "conversation-preferences/query", ids[0]!);
  expect(pref.memory).toContain("记住周五开会");
  expect(pref.memory_revision).toBe(1);
  const pendingRefresh = page.waitForResponse("**/ai-runs/messages/query");
  await fixturePost(page, service + "/test/message", {
    data: { index: 2, type: "voice", content: { transcript: null } },
  });
  expect((await (await pendingRefresh).json()).items[0].type).toBe("voice");
  const summary = page.locator(".ai-runs > summary");
  await expect(summary).toHaveText("AI 工作台 · 1 条待处理");
  await expect(page.locator(".log-pending > summary")).toHaveText("待处理消息");
  await expect(page.locator(".log-pending-item")).toHaveCount(1);
  await expect(
    page.getByRole("button", { name: "处理未处理消息", exact: true }),
  ).toBeEnabled();
  await fixturePost(page, service + "/test/message", {
    data: { index: 2, type: "voice", content: { transcript: "改为周六" } },
  });
  await expect(summary).toHaveText("AI 工作台 · 1 条待处理");
  await expect(page.locator(".log-pending-item")).toHaveText(/改为周六/);
  await page
    .getByRole("button", { name: "处理未处理消息", exact: true })
    .click();
  await expect(page.locator(".ai-reply")).toHaveCount(1);
  await expect(page.locator(".ai-runs")).toContainText("已发送");
  const other = await post(page, "conversation-preferences/query", ids[1]!);
  expect(other.memory).toBe("");
  await page.screenshot({
    path:
      (process.env.BRIDGE_TEST_OUTPUT || "../../.local") +
      "/ai-config-acceptance/ai-memory-desktop.png",
    fullPage: true,
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.screenshot({
    path:
      (process.env.BRIDGE_TEST_OUTPUT || "../../.local") +
      "/ai-config-acceptance/ai-memory-mobile.png",
    fullPage: true,
  });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
});

test("log details are lazy, failures can retry, and refresh preserves open JSON", async ({
  page,
  context,
}) => {
  await page.goto(`/workspace/${ids[0]!.account_id}/agents`);
  await addApi(page, "日志测试连接");
  const card = blankCard();
  card.data.name = "日志角色";
  await post(page, "role-cards/create", { card });
  await post(page, "conversation-preferences/update", {
    ...ids[0]!,
    expected_revision: 0,
    ai_enabled: true,
    ai_max_retries: 0,
  });
  await fixturePost(page, service + "/test/message", {
    data: { index: 1, content: { text: "日志合成消息" } },
  });
  await fixturePost(page, service + "/test/fail-next", { data: {} });
  let detailRequests = 0;
  await page.route("**/api/v1/logs/get", async (route) => {
    detailRequests++;
    await route.continue();
  });
  await page.goto(`/workspace/${ids[0]!.account_id}/logs`);
  await page
    .getByLabel("会话", { exact: true })
    .selectOption(ids[0]!.conversation_id);
  await page
    .getByRole("button", { name: "处理未处理消息", exact: true })
    .click();
  await expect(
    page.getByRole("button", { name: "重试并恢复自动处理", exact: true }),
  ).toBeVisible();
  expect(
    (await post(page, "conversation-preferences/query", ids[0]!))
      .memory_revision,
  ).toBe(0);
  await expect(page.locator(".log-entry")).toHaveCount(1);
  expect(detailRequests).toBe(0);
  const failedId = await page
    .locator(".log-entry")
    .first()
    .getAttribute("data-log-id");
  const failed = page.locator(`[data-log-id="${failedId}"]`);
  await failed.locator(":scope > summary").click();
  const raw = failed
    .locator(".log-json")
    .filter({ has: page.locator("summary", { hasText: "非 JSON 响应正文" }) });
  await raw.locator("summary").click();
  await expect(raw.locator("pre")).toContainText(
    "synthetic provider unavailable",
  );
  await page
    .getByRole("button", { name: "重试并恢复自动处理", exact: true })
    .click();
  await expect(page.locator(".ai-reply")).toHaveCount(1);
  await expect(page.locator(".log-entry")).toHaveCount(2);
  await expect(raw.locator("pre")).toBeVisible();
  const complete = page.locator(".log-entry").filter({
    has: page.locator("summary strong", { hasText: "会话调用 · 完成" }),
  });
  await complete.locator(":scope > summary").click();
  await expect(complete.getByText(/Token：输入 未知/)).toBeVisible();
  await expect(complete.getByText(/本批 1 条 · 原图 0 张/)).toBeVisible();
  const request = complete
    .locator(".log-json")
    .filter({ has: page.locator("summary", { hasText: "实际请求 JSON" }) });
  await request.locator("summary").click();
  await expect(request.locator("pre")).toContainText("日志合成消息");
  await expect(request.locator("pre")).not.toContainText(
    "synthetic-browser-key",
  );
  await request
    .getByRole("button", { name: "复制 实际请求 JSON", exact: true })
    .click();
  await expect(page.getByText(/已复制当前显示内容/)).toBeVisible();
  await page.getByRole("button", { name: "刷新日志", exact: true }).click();
  await expect(request.locator("pre")).toBeVisible();
  await expect(page.getByLabel("会话", { exact: true })).toHaveValue(
    ids[0]!.conversation_id,
  );
  await page.getByLabel("调用状态", { exact: true }).selectOption("failed");
  await expect(page.locator(".log-entry")).toHaveCount(1);
  const other = await context.newPage();
  await other.goto(`/workspace/${ids[1]!.account_id}/logs`);
  await expect(other.locator(".log-entry")).toHaveCount(2); // Global text and image tests only.
  await expect(other.locator(".log-entry")).not.toContainText(["会话调用"]);
  await page.getByLabel("调用状态", { exact: true }).selectOption("");
  await page
    .getByRole("button", { name: "清空当前账号日志", exact: true })
    .click();
  await page.getByRole("button", { name: "取消", exact: true }).click();
  await expect(page.locator(".log-entry")).toHaveCount(2);
  await page
    .getByRole("button", { name: "清空当前账号日志", exact: true })
    .click();
  await page.getByRole("button", { name: "清空", exact: true }).click();
  await expect(page.locator(".log-entry")).toHaveCount(0);
  expect(
    (await post(page, "conversation-preferences/query", ids[0]!))
      .memory_revision,
  ).toBe(1);
  await expect(page.locator(".ai-reply")).toHaveCount(1);
  await other.close();
});

test("source logs paginate, filter by time and preserve loaded details across updates", async ({
  page,
}) => {
  await fixturePost(page, service + "/test/source-logs", {
    data: { count: 35 },
  });
  await page.goto(`/workspace/${ids[0]!.account_id}/logs`);
  await page.getByRole("tab", { name: "后端读取", exact: true }).click();
  await page
    .getByLabel("会话", { exact: true })
    .selectOption(ids[0]!.conversation_id);
  await expect(page.locator(".log-entry")).toHaveCount(30);
  // Deliver a live change while the next page is still in flight.
  let releaseNextPage!: () => void;
  let nextPageStarted!: () => void;
  const holdNextPage = new Promise<void>((resolve) => {
    releaseNextPage = resolve;
  });
  const nextPageRequested = new Promise<void>((resolve) => {
    nextPageStarted = resolve;
  });
  let blockNextPage = true;
  await page.route("**/api/v1/logs/query", async (route) => {
    if (!blockNextPage || !route.request().postDataJSON()?.cursor)
      return route.continue();
    blockNextPage = false;
    const response = await route.fetch();
    nextPageStarted();
    await holdNextPage;
    await route.fulfill({ response });
  });
  await page.getByRole("button", { name: "加载更多日志", exact: true }).click();
  await nextPageRequested;
  await fixturePost(page, service + "/test/source-logs", {
    data: { count: 1 },
  });
  await page.waitForTimeout(500); // Allow the live-event debounce while the page is held.
  releaseNextPage();
  await expect(page.locator(".log-entry")).toHaveCount(36);
  const oldest = page.locator(".log-entry").last();
  const id = await oldest.getAttribute("data-log-id");
  const anchored = page.locator(`[data-log-id="${id}"]`);
  await anchored.locator(":scope > summary").click();
  const result = anchored
    .locator(".log-json")
    .filter({ has: page.locator("summary", { hasText: "标准化读取结果" }) });
  await result.locator("summary").click();
  await expect(result.locator("pre")).toContainText("合成读取记录");
  await anchored.scrollIntoViewIfNeeded();
  await fixturePost(page, service + "/test/source-logs", {
    data: { count: 1 },
  });
  await expect(page.locator(".log-entry")).toHaveCount(37);
  await expect(result.locator("pre")).toBeVisible();
  await page.getByLabel("开始时间", { exact: true }).fill("2099-01-01T00:00");
  await expect(page.locator(".log-entry")).toHaveCount(0);
  await page.getByLabel("开始时间", { exact: true }).fill("");
  await expect(page.locator(".log-entry")).toHaveCount(30);
  await page.setViewportSize({ width: 390, height: 844 });
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path:
      (process.env.BRIDGE_TEST_OUTPUT || "../../.local") +
      "/logs-acceptance/logs-mobile.png",
    fullPage: true,
  });
});

test("real CRUD uses encrypted keys, preserves omitted keys, and shares across accounts", async ({
  page,
}) => {
  await page.goto(`/workspace/${ids[0]!.account_id}/agents`);
  await addApi(page, "第一连接");
  await page.getByRole("button", { name: "配置 第一连接" }).click();
  await expect(
    page.getByText("首选 · 第一连接", { exact: false }).first(),
  ).toBeVisible();
  const key = page.getByLabel("API 密钥（留空保留原密钥）", { exact: true });
  await expect(key).toHaveValue("");
  const profiles = await post(page, "api-profiles/query");
  expect(JSON.stringify(profiles)).not.toContain("synthetic-browser-key");
  await page.getByLabel("配置名称 *", { exact: true }).fill("改名连接");
  await page.getByRole("button", { name: "测试并保存", exact: true }).click();
  await expect(
    page.getByText("API 配置已保存，所有微信账号共用。", { exact: true }),
  ).toBeVisible();
  expect((await post(page, "api-profiles/query")).items[0].key_readable).toBe(
    true,
  );
  await page.getByRole("button", { name: "配置 改名连接" }).click();
  await key.fill("synthetic-rotated-key");
  await page.getByRole("button", { name: "测试并保存", exact: true }).click();
  await expect(
    page.getByRole("button", { name: "配置 改名连接" }),
  ).toBeEnabled();
  await page.getByRole("button", { name: "配置 改名连接" }).click();
  await expect(key).toHaveValue("");
  await page.goto(`/workspace/${ids[1]!.account_id}/agents`);
  await page.locator(".role-list-item").filter({ hasText: "改名连接" }).click();
  await expect(page.getByLabel("配置名称 *", { exact: true })).toHaveValue(
    "改名连接",
  );
  await page.reload();
  await page.locator(".role-list-item").filter({ hasText: "改名连接" }).click();
  await expect(key).toHaveValue("");
  const policy = await post(page, "agents/query");
  await post(page, "agents/update", {
    agents: policy.agents,
    routes: {
      text: ["codex-cli"],
      image: ["vidu"],
      video: ["vidu"],
      asr: ["bailian"],
      tts: ["bailian"],
    },
    expected_revision: policy.revision,
  });
  await page
    .getByRole("button", { name: "删除 API 配置", exact: true })
    .click();
  await expect(page.getByRole("dialog")).toContainText("改名连接");
  await page.getByRole("button", { name: "删除", exact: true }).click();
  await expect(page.locator(".role-list-item")).toHaveCount(0);
  expect((await post(page, "ai-defaults/query")).api_profile_id).toBe(
    "codex-cli",
  );
});

test("provider presets support protocol switches, editable models, validation and narrow layout", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto(`/workspace/${ids[0]!.account_id}/agents`);
  await addApi(page, "Gemini 连接", "gemini");
  await page.getByRole("button", { name: "配置 Gemini 连接" }).click();
  await page
    .getByLabel("接口协议 *", { exact: true })
    .selectOption("openai_chat_completions");
  await expect(page.getByLabel("API 基础地址 *", { exact: true })).toHaveValue(
    "https://generativelanguage.googleapis.com/v1beta/openai",
  );
  await page.getByLabel("API 密钥（留空保留原密钥）").fill("synthetic-key");
  await page
    .getByLabel("模型名 *", { exact: true })
    .fill("future-gemini-model");
  await page.getByRole("button", { name: "测试并保存", exact: true }).click();
  await expect(
    page.getByText("API 配置已保存，所有微信账号共用。", { exact: true }),
  ).toBeVisible();
  await page.getByRole("button", { name: "配置 Gemini 连接" }).click();
  await page
    .getByLabel("API 基础地址 *", { exact: true })
    .fill("https://example.test/v1?key=synthetic");
  await page.getByRole("button", { name: "测试并保存", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("请求格式不正确");
  expect(
    (await post(page, "api-profiles/query")).items[0].base_url,
  ).not.toContain("example.test");
  await page
    .getByLabel("API 基础地址 *", { exact: true })
    .fill("https://generativelanguage.googleapis.com/v1beta/openai");
  await page.getByRole("button", { name: "测试并保存", exact: true }).click();
  await expect(
    page.getByText("API 配置已保存，所有微信账号共用。", { exact: true }),
  ).toBeVisible();
  for (const provider of ["anthropic", "grok", "deepseek", "custom"]) {
    await page
      .getByRole("button", { name: "＋ 新增 Agent", exact: true })
      .click();
    await page.getByLabel("服务商 *", { exact: true }).selectOption(provider);
    if (provider === "anthropic")
      await expect(
        page.getByLabel("Anthropic API 版本 *", { exact: true }),
      ).toHaveValue("2026-10-21");
    if (provider === "custom") {
      await expect(
        page.getByLabel("接口协议 *", { exact: true }).locator("option"),
      ).toHaveCount(4);
      await page
        .getByLabel("API 基础地址 *", { exact: true })
        .fill("http://127.0.0.1:9999/v1");
    }
    await page.getByLabel("配置名称 *", { exact: true }).fill(provider);
    await page.getByLabel("模型名 *", { exact: true }).fill("custom-model-id");
    await page.getByLabel("API 密钥 *", { exact: true }).fill("synthetic-only");
    await page.getByRole("button", { name: "测试并新增", exact: true }).click();
    await expect(
      page.getByText("API 配置已保存，所有微信账号共用。", { exact: true }),
    ).toBeVisible();
  }
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path:
      (process.env.BRIDGE_TEST_OUTPUT || "../../.local") +
      "/ai-config-acceptance/api-mobile.png",
    fullPage: true,
  });
});

test("default inheritance and deletion protection work across two open account pages", async ({
  page,
  context,
}) => {
  const card = blankCard();
  card.data.name = "默认角色";
  const first = await post(page, "role-cards/create", { card });
  await page.goto(`/workspace/${ids[0]!.account_id}/agents`);
  await addApi(page, "默认连接");
  await page.getByRole("button", { name: "配置 默认连接" }).click();
  const one = (await post(page, "api-profiles/query")).items[0];
  const other = await context.newPage();
  await other.goto(`/workspace/${ids[1]!.account_id}/conversations`);
  await other
    .getByRole("button", { name: "会话设置：合成联系人", exact: true })
    .click();
  await expect(
    other.getByRole("combobox", { name: "API 配置", exact: true }),
  ).toHaveCount(0);
  await expect(other.getByText(/全局文字 Agent/)).toContainText("默认连接");
  await toggle(other);
  await expect(other.getByRole("switch")).toBeChecked();
  await other.getByLabel(/记忆 可随时编辑/).fill("保留草稿");
  await expect(page.locator(".role-list-item")).toContainText("1 个会话使用");
  await page
    .getByRole("button", { name: "删除 API 配置", exact: true })
    .click();
  await expect(page.getByRole("alert")).toContainText("1 个会话使用");
  await page.getByRole("button", { name: "取消", exact: true }).click();
  await addApi(page, "第二连接", "deepseek");
  const updated = await post(page, "agents/query");
  updated.routes.text.reverse();
  await post(page, "agents/update", {
    agents: updated.agents,
    routes: updated.routes,
    expected_revision: updated.revision,
  });
  await expect(other.getByLabel(/记忆 可随时编辑/)).toHaveValue("保留草稿");
  await other.getByRole("button", { name: "保存会话设置" }).click();
  await expect(
    other.getByText("会话设置已保存", { exact: true }),
  ).toBeVisible();
  const pref = await post(page, "conversation-preferences/query", ids[1]!);
  expect(pref.role_card_code).toBeNull();
  expect(pref.api_profile_id).toBeNull();
  expect(pref.memory).toBe("保留草稿");
  card.data.name = "第二角色";
  const second = await post(page, "role-cards/create", { card });
  await page.getByRole("link", { name: "角色卡", exact: true }).click();
  await page.locator(".role-list-item").filter({ hasText: "第二角色" }).click();
  await page
    .getByRole("button", { name: "设为默认角色卡", exact: true })
    .click();
  await other.getByRole("combobox", { name: "角色卡", exact: true }).click();
  await expect(
    other.getByRole("option", { name: "使用全局默认 · 第二角色", exact: true }),
  ).toBeVisible();
  await other
    .getByRole("combobox", { name: "角色卡", exact: true })
    .press("Escape");
  expect(
    (await post(page, "conversation-preferences/query", ids[1]!)).effective
      .api_profile_id,
  ).toBe(updated.routes.text[0]);
  expect((await post(page, "ai-defaults/query")).role_card_code).toBe(
    second.card_code,
  );
  await expect(
    page.locator(".role-list-item").filter({ hasText: first.card_code }),
  ).toContainText("0 个会话使用");
  await other.close();
});

test("missing defaults leave switch off with actionable links; explicit bindings and memory persist", async ({
  page,
}) => {
  await page.goto(`/workspace/${ids[0]!.account_id}/conversations`);
  await toggle(page);
  await expect(page.getByRole("switch")).not.toBeChecked();
  await expect(page.getByRole("alert")).toContainText("默认角色卡");
  await expect(
    page.getByRole("link", { name: "管理 API 配置", exact: true }),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "会话设置：合成联系人", exact: true })
    .click();
  await page.getByLabel(/记忆 可随时编辑/).fill("AI 关闭也保留");
  await page.getByRole("button", { name: "保存会话设置", exact: true }).click();
  await expect(page.getByText("会话设置已保存", { exact: true })).toBeVisible();
  await page.reload();
  await page
    .getByRole("button", { name: "会话设置：合成联系人", exact: true })
    .click();
  await expect(page.getByLabel(/记忆 可随时编辑/)).toHaveValue("AI 关闭也保留");
  expect(
    (await post(page, "conversation-preferences/query", ids[1]!)).memory,
  ).toBe("");
});

test("API drafts survive external edits, failed saves and navigation prompts", async ({
  page,
}) => {
  await page.goto(`/workspace/${ids[0]!.account_id}/agents`);
  await addApi(page, "草稿测试");
  await page.getByRole("button", { name: "配置 草稿测试" }).click();
  await page.getByLabel("模型名 *", { exact: true }).fill("unsaved-model");
  await page
    .getByLabel("API 密钥（留空保留原密钥）", { exact: true })
    .fill("synthetic-unsaved-key");
  const saved = (await post(page, "api-profiles/query")).items[0];
  const {
    is_default,
    usage_count,
    has_key,
    key_readable,
    verification,
    revision,
    created_at,
    updated_at,
    ...fields
  } = saved;
  await post(page, "api-profiles/update", {
    ...fields,
    name: "其他页面改名",
    expected_revision: revision,
  });
  await expect(page.getByText(/配置已在其他位置变更/)).toBeVisible();
  await page.getByRole("button", { name: "测试并保存", exact: true }).click();
  await expect(page.getByRole("alert")).toContainText("重新加载");
  await expect(page.getByLabel("模型名 *", { exact: true })).toHaveValue(
    "unsaved-model",
  );
  await page.getByRole("link", { name: "角色卡", exact: true }).click();
  await page
    .getByRole("button", { name: "Close this dialog", exact: true })
    .click();
  await expect(page.getByLabel("模型名 *", { exact: true })).toHaveValue(
    "unsaved-model",
  );
  await page.getByRole("link", { name: "角色卡", exact: true }).click();
  await page.getByRole("button", { name: "放弃修改", exact: true }).click();
  await page.getByRole("link", { name: "全局 Agent", exact: true }).click();
  await page.locator(".role-list-item").click();
  await expect(
    page.getByLabel("API 密钥（留空保留原密钥）", { exact: true }),
  ).toHaveValue("");
  await page.getByLabel("模型名 *", { exact: true }).fill("saved-on-leave");
  await page.getByRole("link", { name: "角色卡", exact: true }).click();
  await page.getByRole("button", { name: "保存并离开", exact: true }).click();
  await expect(
    page.getByRole("heading", { name: "角色卡", exact: true }),
  ).toBeVisible();
  expect((await post(page, "api-profiles/query")).items[0].model).toBe(
    "saved-on-leave",
  );
  expect(
    await page.evaluate(
      () => JSON.stringify(localStorage) + JSON.stringify(sessionStorage),
    ),
  ).not.toContain("synthetic-unsaved-key");
});

test("新增和修改 Agent 在一个事务中应用能力和顺序", async ({ page }, info) => {
  await page.setViewportSize({ width: 1440, height: 1024 });
  await page.goto("/agents");
  await page.getByRole("button", { name: "＋ 新增 Agent" }).click();
  await page.getByLabel("配置名称 *").fill("写作助手");
  await page.getByLabel("模型名 *").fill("synthetic-writer");
  await page.getByLabel("文字生成调用位置").selectOption("1");
  await expect(
    page.getByRole("switch", { name: "启用服务", exact: true }),
  ).toBeChecked();
  await page.screenshot({
    path: info.outputPath("add-agent.png"),
    animations: "disabled",
  });
  await page.getByLabel("API 密钥 *").fill("synthetic-only");
  await page.getByRole("button", { name: "测试连接", exact: true }).click();
  await expect(page.getByText(/文本与 JSON 测试通过/)).toBeVisible();
  expect((await post(page, "api-profiles/query")).items).toHaveLength(0);
  await page.getByRole("button", { name: "测试并新增" }).click();
  await expect(page.getByText(/API 配置已保存/)).toBeVisible();
  const before = await post(page, "agents/query");
  const id = before.routes.text[1];
  expect(before.names[id]).toBe("写作助手");
  expect(before.agents[id].enabled).toBe(true);
  await page.screenshot({
    path: info.outputPath("agents.png"),
    animations: "disabled",
  });
  await page.getByRole("button", { name: "配置 写作助手" }).click();
  await page.getByLabel("模型名 *").fill("invalid-model");
  await page.getByLabel("文字生成调用位置").selectOption("0");
  await page.getByRole("button", { name: "测试并保存" }).click();
  await expect(page.getByRole("alert")).toContainText("认证失败");
  await expect(page.getByLabel("模型名 *")).toHaveValue("invalid-model");
  expect((await post(page, "agents/query")).routes.text).toEqual(
    before.routes.text,
  );
  await page.getByLabel("模型名 *").fill("synthetic-editor");
  await page.getByRole("button", { name: "测试并保存" }).click();
  await expect(page.getByText(/API 配置已保存/)).toBeVisible();
  expect((await post(page, "agents/query")).routes.text).toEqual([
    id,
    "codex-cli",
  ]);
  expect((await post(page, "api-profiles/query")).items[0].model).toBe(
    "synthetic-editor",
  );
});
