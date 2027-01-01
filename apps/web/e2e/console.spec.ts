import { test, expect } from "@playwright/test";
import { mockAuthenticatedSession } from "./auth-fixture";
import { message, messagePage } from "../tests/message-fixtures";
import { snapshot } from "../tests/fixtures";

for (const width of [1360, 390])
  test("全局工作台 " + width, async ({ page }, info) => {
    await page.setViewportSize({ width, height: 880 });
    await page.routeWebSocket("**/api/v1/events", () => {});
    const item = {
      account_id: "synthetic-account-1",
      conversation_id: "a",
      name: "山野露营群",
      run_id: "r1",
      started_at: "2026-12-31T03:45:00Z",
      status: "failed",
      delivery: "not_required",
      profile: "Codex CLI",
      error: "生成超时，请稍后重试。",
      steps: {
        "first/视频": "未读取",
        "m/0–2s 画面": "已完成 · vidu",
        "m/0–2s 对白": "已完成 · bailian",
      },
      enabled: true,
      manual: false,
      attention: true,
      memory_only: false,
      preview: "@青屿 视频里哪里适合搭帐篷？",
    };
    const actions: string[] = [];
    const supported = {
      "codex-cli": ["text"],
      vidu: ["image", "video"],
      bailian: ["asr", "tts"],
      test: ["text", "image"],
    };
    const policy = {
      revision: 1,
      names: {
        "codex-cli": "Codex CLI",
        vidu: "Vidu",
        bailian: "阿里云百炼",
        test: "备用服务",
      },
      supported,
      agents: Object.fromEntries(
        Object.entries(supported).map(([id, capabilities]) => [
          id,
          { enabled: true, capabilities },
        ]),
      ),
      routes: {
        text: ["codex-cli"],
        image: ["vidu"],
        video: ["vidu"],
        asr: ["bailian"],
        tts: ["bailian"],
      },
      asr_workspace: "",
      asr_configured: false,
    };
    let memory =
      "【集合时间与地点】\n本周六上午 9 点在北门集合，一起去湖边营地。\n\n【装备与分工】\n林夏带两顶帐篷，陈远带卡式炉。每个人记得带自己的餐具。\n\n【待确认事项】\n周五晚上核对人数。";
    let version = 0;
    const prefs = (body: Record<string, unknown>) => ({
      ...body,
      revision: 0,
      memory_revision: version,
      ai_enabled: true,
      role_card_code: null,
      memory,
    });
    await page.route("**/api/v1/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (await mockAuthenticatedSession(route, path)) return;
      const body = route.request().postDataJSON();
      if (path.endsWith("accounts/query"))
        return route.fulfill({ json: snapshot() });
      if (path.endsWith("/messages/query"))
        return route.fulfill({
          json: messagePage(
            body.account_id,
            body.conversation_id,
            [
              "周六上午去露营，大家几点集合呀？",
              "早上 9 点在北门集合，帐篷和天幕都安排好啦。",
              "我带两顶帐篷，周五晚上再核对人数。",
              "那我带卡式炉，大家记得带餐具。",
              "@青屿 视频里哪里适合搭帐篷？",
            ].map((text, i) => {
              const m = message(i, i === 1);
              m.content.text = text;
              m.sender.nickname = ["林夏", "青屿", "林夏", "陈远", "阿哲"][i]!;
              return m;
            }),
          ),
        });
      if (path.endsWith("/role-cards/query"))
        return route.fulfill({
          json: { items: [{ card_code: "a", name: "小岚", is_default: true }] },
        });
      if (path.endsWith("/conversation-preferences/query"))
        return route.fulfill({ json: prefs(body) });
      if (path.endsWith("/conversation-preferences/update")) {
        if (body.expected_memory_revision !== version)
          return route.fulfill({
            status: 409,
            json: { code: "ai_memory_conflict", message: "记忆已更新" },
          });
        memory = body.memory;
        version++;
        return route.fulfill({ json: prefs(body) });
      }
      if (path.endsWith("workbench/query"))
        return route.fulfill({
          json: {
            counts: { all: 3, pending: 2, paused: 0 },
            more: false,
            items: [
              item,
              {
                ...item,
                conversation_id: "b",
                name: "林青",
                delivery: "unknown",
                status: "completed",
                preview: "周五的会议改时间了吗？",
              },
              {
                ...item,
                conversation_id: "c",
                name: "陈悦",
                delivery: "sent",
                status: "completed",
                attention: false,
                preview: "明天见！",
                error: null,
              },
            ].map((a) => ({
              ...a,
              conversation: {
                ...a,
                category: a.conversation_id === "a" ? "group" : "contact",
                is_container: false,
                last_message_at: a.started_at,
              },
            })),
          },
        });
      if (path.endsWith("workbench/pause")) {
        actions.push(body.operation);
        item.manual =
          body.operation === "pause" || body.operation === "inspect";
        return route.fulfill({
          json: { paused: item.manual, count: 5, through: 6 },
        });
      }
      if (path.endsWith("ai-runs/retry")) actions.push("retry");
      if (path.endsWith("agents/update")) Object.assign(policy, body);
      if (path.includes("/agents/"))
        return route.fulfill({ json: path.endsWith("vidu") ? {} : policy });
      if (path.endsWith("api-profiles/query"))
        return route.fulfill({ json: { items: [], presets: [] } });
      return route.fulfill({ json: {} });
    });
    await page.goto("/");
    await expect(page.getByRole("heading", { name: "会话" })).toBeVisible();
    const check = async () =>
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBeLessThanOrEqual(width);
    if (width === 390)
      await page.getByRole("button", { name: /山野露营群/ }).click();
    await page.getByRole("button", { name: /处理详情/ }).click();
    await page.getByText("生成超时，请稍后重试。").waitFor();
    await expect(page.getByText("视频 2 · 0–2s 对白")).toBeVisible();
    await check();
    await page.getByRole("button", { name: /收起详情/ }).click();
    await page.screenshot({
      path: info.outputPath("overview.png"),
      fullPage: true,
    });
    await page.getByRole("button", { name: "记忆", exact: true }).click();
    await expect(page.getByLabel("会话记忆正文")).toHaveValue(/装备与分工/);
    await expect(page.getByText("林夏", { exact: true }).last()).toBeVisible();
    await page.screenshot({ path: info.outputPath("memory.png") });
    if (width === 1360) {
      const input = page.getByLabel("会话记忆正文");
      await input.fill(memory.replace("9 点", "9 点半"));
      memory += "\nAI 新增装备清单";
      version++;
      await input.press("Control+s");
      await expect(input).toHaveValue(/AI 新增装备清单/);
      expect(memory).toContain("9 点半");
      await input.fill(memory.replace("9 点半", "10 点"));
      memory = memory.replace("9 点半", "11 点");
      version++;
      await input.press("Control+s");
      await expect(page.getByText(/记忆同时被修改/)).toBeVisible();
      await expect(input).toHaveValue(/10 点/);
      expect(memory).toContain("11 点");
      await page
        .getByRole("button", { name: "保留当前编辑，稍后保存" })
        .click();
      await input.press("Control+s");
      await expect.poll(() => memory).toContain("10 点");
    }
    await page.getByRole("button", { name: "返回", exact: true }).click();
    page.once("dialog", (d) => d.dismiss());
    await page.getByText("重试生成").click();
    expect(actions).toEqual([]);
    await page.getByText("暂停 AI", { exact: true }).click();
    await page.getByText("恢复 AI", { exact: true }).click();
    await expect(page.getByRole("radio").first()).toBeChecked();
    await page.getByText("确认恢复").click();
    await expect.poll(() => actions).toEqual(["pause", "inspect", "memory"]);
    if (width === 390) await page.getByText("← 会话").click();
    await page.getByText("林青", { exact: true }).click();
    await expect(page.getByText(/系统不会自动重发/)).toBeVisible();
    await expect(page.getByText("重试未发送部分")).toHaveCount(0);
    await page.getByRole("link", { name: "全局 Agent" }).click();
    await page.getByLabel("文字生成添加服务").selectOption("test");
    await page.getByRole("button", { name: "保存配置", exact: true }).click();
    await expect(page.getByText("已应用到全部微信账号")).toBeVisible();
    expect(policy.routes.text).toEqual(["codex-cli", "test"]);
    expect(policy.routes.asr).toEqual(["bailian"]);
    await check();
    await page.screenshot({
      path: info.outputPath("agents.png"),
      fullPage: true,
    });
  });
