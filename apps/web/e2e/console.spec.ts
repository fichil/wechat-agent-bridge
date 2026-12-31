import { test, expect } from "@playwright/test";
import { mockAuthenticatedSession } from "./auth-fixture";
import { snapshot } from "../tests/fixtures";

for (const width of [1360, 390])
  test("全局工作台 " + width, async ({ page }, info) => {
    await page.setViewportSize({ width, height: 880 });
    await page.routeWebSocket("**/api/v1/events", () => {});
    const item = {
      account_id: "synthetic-account-1",
      conversation_id: "a",
      name: "项目讨论组",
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
      preview: "请帮我看看第二段视频，说的是蓝色盒子吗？",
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
    await page.route("**/api/v1/**", async (route) => {
      const path = new URL(route.request().url()).pathname;
      if (await mockAuthenticatedSession(route, path)) return;
      const body = route.request().postDataJSON();
      if (path.endsWith("accounts/query"))
        return route.fulfill({ json: snapshot() });
      if (path.endsWith("workbench/query"))
        return route.fulfill({
          json: {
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
            ],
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
    await expect(page.getByRole("heading", { name: "运行总览" })).toBeVisible();
    const check = async () =>
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBeLessThanOrEqual(width);
    await page.getByText("生成超时，请稍后重试。").waitFor();
    await expect(page.getByText("视频 2 · 0–2s 对白")).toBeVisible();
    await check();
    await page.screenshot({
      path: info.outputPath("overview.png"),
      fullPage: true,
    });
    page.once("dialog", (d) => d.dismiss());
    await page.getByText("重试生成").click();
    expect(actions).toEqual([]);
    await page.getByText("暂停 AI", { exact: true }).click();
    await page.getByText("恢复 AI", { exact: true }).click();
    await expect(page.getByRole("radio").first()).toBeChecked();
    await page.getByText("确认恢复").click();
    await expect.poll(() => actions).toEqual(["pause", "inspect", "memory"]);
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
