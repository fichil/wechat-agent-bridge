import { expect, test } from "vitest";
import { edits, mergeMemory } from "../src/text-edits";
test("会议时间与新增物品可以分别保存，保留空行", () => {
  expect(
    mergeMemory("9点\n\n帐篷\n", "9点半\n\n帐篷\n", "9点\n\n两顶帐篷\n"),
  ).toBe("9点半\n\n两顶帐篷\n");
  expect(mergeMemory("9点", "9点半", "9点\n两顶帐篷")).toBe("9点半\n两顶帐篷");
});
test("重叠修改、同一位置的插入和删除重写需要人工核对", () => {
  expect(mergeMemory("9点", "9点半", "10点")).toBeNull();
  expect(mergeMemory("9点", "9点\n帐篷", "9点\n炉子")).toBeNull();
  expect(mergeMemory("北门\n9点", "南门\n9点", "改为线上开会")).toBeNull();
  expect(mergeMemory("北门\n9点", "", "北门\n10点")).toBeNull();
  expect(mergeMemory("北门\n9点", "南门\n9点", "南门\n9点")).toBe("南门\n9点");
});
test("长文档多处独立修改与后台更新可以合并", () => {
  const base = Array.from(
    { length: 150 },
    (_, i) => "【小节" + i + "】\n" + "原文内容".repeat(30) + i,
  ).join("\n");
  const mine = base.replace("小节0", "目的地").replace("小节149", "费用");
  const latest = base.replace("小节89", "随身物品");
  expect(edits(base, mine)).toHaveLength(2);
  expect(mergeMemory(base, mine, latest)).toBe(
    mine.replace("小节89", "随身物品"),
  );
});
