<script setup lang="ts">
import {
  computed,
  nextTick,
  onMounted,
  onBeforeUnmount,
  ref,
  watch,
} from "vue";
import { edits, draftPrefix } from "../text-edits";
import { authState } from "../auth";
import type { Message } from "../api";
type Field = { key: string; label: string; text: string; base: string };
const props = defineProps<{
  title: string;
  identity: string;
  fields: Field[];
  start: string;
  busy: boolean;
  dirty: boolean;
  error: string;
  save: () => Promise<boolean>;
  messages?: Message[];
  conflict?: string;
  roleCode?: string;
}>();
const emit = defineEmits<{
  change: [key: string, text: string];
  close: [];
  resolve: [text: string];
}>();
const key = ref(props.start),
  active = computed(
    () => props.fields.find((f) => f.key === key.value) ?? props.fields[0]!,
  );
const role = computed(() => props.fields.length > 1);
const other = ref(props.fields.find((f) => f.key !== props.start)?.key);
const text = computed(() => active.value.text);
const area = ref<HTMLTextAreaElement>(),
  findBox = ref<HTMLInputElement>(),
  mirror = ref<HTMLDivElement>();
const size = ref(16),
  spacing = ref(1.95),
  focus = ref(false),
  left = ref(false),
  right = ref(window.innerWidth >= 1000),
  diff = ref(false);
const find = ref(false),
  query = ref(""),
  replacement = ref(""),
  cursor = ref(0);
const saved = ref(""),
  storageWarning = ref(false),
  restore = ref(false);
const narrow = ref(window.innerWidth < 760);
const conflict = computed(() => props.conflict !== undefined);
const baseLines = computed(() => active.value.base.split("\n"));
const changes = computed(() => edits(active.value.base, text.value));
const outline = computed(() => {
  const points: { label: string; at: number }[] = [];
  for (const m of text.value.matchAll(
    /^(?:#{1,6}\s+(.+)|【([^】\n]+)】|(\d+[、.]\s*.+))\s*$/gm,
  ))
    points.push({
      label: (m[1] || m[2] || m[3] || "").trim().slice(0, 80),
      at: m.index!,
    });
  return points;
});
const position = computed(() => {
  const s = text.value.slice(0, cursor.value);
  return (
    "第 " +
    s.split("\n").length +
    " 行，第 " +
    (cursor.value - s.lastIndexOf("\n")) +
    " 列"
  );
});
const matches = computed(() => {
  const list: number[] = [];
  if (query.value)
    for (
      let i = text.value.indexOf(query.value);
      i >= 0;
      i = text.value.indexOf(query.value, i + query.value.length)
    )
      list.push(i);
  return list;
});
const quotes = computed(
  () =>
    props.messages
      ?.flatMap((m) => {
        const value = m.content.text || m.content.transcript;
        return value
          ? [
              {
                id: m.message_id,
                from: m.sender.nickname || (m.is_self ? "我" : "对方"),
                value,
              },
            ]
          : [];
      })
      .slice(-80)
      .reverse() || [],
);
type State = { text: string; at: number; end: number; scroll: number };
type History = { past: State[]; future: State[]; last?: State };
const history = ref<Record<string, History>>({});
function stack() {
  return (history.value[key.value] ??= { past: [], future: [] });
}
function snapshot(): State {
  const el = area.value;
  return {
    text: text.value,
    at: el?.selectionStart || 0,
    end: el?.selectionEnd || 0,
    scroll: el?.scrollTop || 0,
  };
}
function remember() {
  if (!area.value) return;
  const s = snapshot();
  cursor.value = s.at;
  stack().last = s;
}
async function place(at: number, end = at, scroll?: number) {
  await nextTick();
  const el = area.value;
  if (!el) return;
  el.focus({ preventScroll: true });
  el.setSelectionRange(at, end);
  if (scroll !== undefined) el.scrollTop = scroll;
  else if (mirror.value) {
    const probe = mirror.value;
    probe.style.width = el.clientWidth + "px";
    probe.textContent = text.value.slice(0, at) + "\u200b";
    el.scrollTop = Math.max(0, probe.scrollHeight - el.clientHeight / 3);
  }
  remember();
}
function change(value: string) {
  if (props.busy || restore.value || value === text.value) return;
  const h = stack();
  const before = h.last ?? snapshot();
  if (h.past.at(-1)?.text !== text.value)
    h.past.push({ ...before, text: text.value });
  if (h.past.length > 80) h.past.shift();
  h.future = [];
  emit("change", key.value, value);
  saved.value = "";
  void nextTick(remember);
}
function undo(redo = false) {
  const h = stack(),
    s = (redo ? h.future : h.past).pop();
  if (!s || props.busy) return;
  (redo ? h.past : h.future).push(snapshot());
  emit("change", key.value, s.text);
  void place(s.at, s.end, s.scroll);
}
function switchTo(id: string) {
  remember();
  if (other.value === id) other.value = key.value;
  key.value = id;
  left.value = false;
  const s = stack().last;
  void place(s?.at || 0, s?.end || 0, s?.scroll || 0);
}
function insert(
  value: string,
  from = area.value?.selectionStart || 0,
  to = area.value?.selectionEnd || 0,
) {
  change(text.value.slice(0, from) + value + text.value.slice(to));
  void place(from + value.length);
  if (narrow.value) right.value = left.value = false;
}
function go(back = false) {
  const list = matches.value;
  if (!list.length) return;
  const at = back
    ? ([...list].reverse().find((i) => i < (area.value?.selectionStart || 0)) ??
      list.at(-1)!)
    : (list.find((i) => i >= (area.value?.selectionEnd || 0)) ?? list[0]!);
  void place(at, at + query.value.length);
}
function replace() {
  const i = area.value?.selectionStart || 0;
  const at = matches.value.find((n) => n >= i) ?? matches.value[0];
  if (at !== undefined) insert(replacement.value, at, at + query.value.length);
}
function showFind() {
  find.value = true;
  void nextTick(() => findBox.value?.focus());
}
function hotkey(e: KeyboardEvent) {
  if (e.isComposing) return;
  const k = e.key.toLowerCase();
  if (k === "escape") {
    if (find.value) find.value = false;
    else if (focus.value) focus.value = false;
    else if (!props.busy) emit("close");
    return;
  }
  if (!e.ctrlKey && !e.metaKey) return;
  if (k === "s") {
    e.preventDefault();
    void save(false);
  }
  if (k === "f" || k === "h") {
    e.preventDefault();
    showFind();
  }
  if ((k === "z" || k === "y") && e.target === area.value) {
    e.preventDefault();
    undo(k === "y" || e.shiftKey);
  }
}
function showSide(compare: boolean) {
  diff.value = compare;
  focus.value = false;
  right.value = true;
  left.value = false;
}
watch(
  conflict,
  (yes) => {
    if (yes) showSide(true);
  },
  { immediate: true },
);
const storageKey = computed(() => draftPrefix + props.identity);
type Draft = {
  values: Record<string, { base: string; text: string }>;
  field: string;
  at: number;
  scroll: number;
};
let recovery: Draft | undefined;
function persist() {
  if (authState.invalidating || restore.value) return;
  try {
    const values = Object.fromEntries(
      props.fields
        .filter((f) => f.text !== f.base)
        .map((f) => [f.key, { text: f.text, base: f.base }]),
    );
    if (!Object.keys(values).length) {
      sessionStorage.removeItem(storageKey.value);
      return;
    }
    sessionStorage.setItem(
      storageKey.value,
      JSON.stringify({
        values,
        field: key.value,
        at: cursor.value,
        scroll: area.value?.scrollTop || 0,
      }),
    );
  } catch {
    storageWarning.value = true;
  }
}
function recover() {
  if (!recovery) return;
  for (const f of props.fields) {
    const d = recovery.values[f.key];
    if (!d) continue;
    if (
      d.base !== f.base &&
      f.text !== d.text &&
      !window.confirm(
        f.label +
          " 已在后台变化。将旧草稿放回编辑区并与最新原文对照？确认保存前不会写入。",
      )
    )
      return;
  }
  for (const f of props.fields) {
    const d = recovery.values[f.key];
    if (d) emit("change", f.key, d.text);
  }
  key.value = recovery.field;
  restore.value = false;
  showSide(true);
  void place(recovery.at, recovery.at, recovery.scroll);
}
async function save(close: boolean) {
  if (props.busy || conflict.value || restore.value) return;
  const id = storageKey.value;
  if (await props.save()) {
    try {
      sessionStorage.removeItem(id);
    } catch {}
    saved.value = "已保存";
    if (close) emit("close");
  }
}
function resize() {
  narrow.value = window.innerWidth < 760;
}
watch(() => props.fields.map((f) => f.text), persist);
onMounted(() => {
  window.addEventListener("resize", resize);
  try {
    const raw = sessionStorage.getItem(storageKey.value);
    if (raw) {
      const d: Draft = JSON.parse(raw);
      if (
        props.fields.some(
          (f) => d.values[f.key] && f.text !== d.values[f.key]?.text,
        )
      ) {
        recovery = d;
        restore.value = true;
      } else if (d.field === key.value) {
        void place(d.at, d.at, d.scroll);
        return;
      }
    }
  } catch {
    storageWarning.value = true;
  }
  void place(0);
});
onBeforeUnmount(() => {
  window.removeEventListener("resize", resize);
  persist();
});
</script>

<template>
  <section
    class="studio"
    role="dialog"
    aria-modal="true"
    :aria-label="role ? '角色卡编辑' : '会话记忆编辑'"
    @keydown.stop="hotkey"
  >
    <header>
      <button :disabled="busy" aria-label="返回" @click="emit('close')">
        ←</button
      ><strong>{{ title }}</strong>
      <span class="studio-kind">{{ role ? "角色卡" : "会话记忆" }}</span>
      <RouterLink
        v-if="!role && roleCode"
        :to="{ path: '/role-cards', query: { edit: roleCode } }"
        class="text-action"
        >角色卡 ↗</RouterLink
      >
      <small>{{ dirty ? "有未保存修改" : saved || "已保存" }}</small>
      <ElButton :disabled="busy || conflict || restore" @click="save(false)"
        >保存</ElButton
      >
      <ElButton
        type="primary"
        :disabled="busy || conflict || restore"
        @click="save(true)"
        >保存并返回</ElButton
      >
    </header>
    <p v-if="restore" class="studio-warn">
      有上次未保存的草稿 <button @click="recover">恢复草稿</button
      ><button
        @click="
          restore = false;
          persist();
        "
      >
        放弃旧草稿
      </button>
    </p>
    <p v-if="error || storageWarning" class="studio-warn" role="alert">
      {{ error || "当前浏览器无法暂存草稿，请及时保存。" }}
    </p>
    <div class="studio-body">
      <aside v-if="!focus && (!narrow || left)" class="outline">
        <strong>{{ role ? "角色字段" : "文档大纲" }}</strong>
        <template v-if="role">
          <button
            v-for="f in fields"
            :key="f.key"
            :class="{ chosen: key === f.key }"
            @click="switchTo(f.key)"
          >
            {{ f.label }}
            <small
              >{{ f.text.length }} {{ f.base !== f.text ? "●" : "" }}</small
            >
          </button>
        </template>
        <template v-else>
          <button
            v-for="(item, i) in outline"
            :key="item.at"
            :class="{
              chosen:
                cursor >= item.at && cursor < (outline[i + 1]?.at ?? Infinity),
            }"
            @click="
              place(item.at);
              left = false;
            "
          >
            {{ String(i + 1).padStart(2, "0") }}　{{ item.label }}
          </button>
          <small v-if="!outline.length"
            >用【小标题】或 # 标题分段，即可在此快速定位。</small
          >
          <button @click="insert('\n【小标题】\n')">＋ 插入小标题</button>
        </template>
      </aside>
      <section class="writing">
        <div class="writing-tools">
          <button
            v-if="narrow"
            @click="
              left = !left;
              right = focus = false;
            "
          >
            {{ role ? "字段" : "大纲" }}
          </button>
          <button
            aria-label="撤销"
            :disabled="!stack().past.length || busy"
            @click="undo()"
          >
            ↶
          </button>
          <button
            aria-label="重做"
            :disabled="!stack().future.length || busy"
            @click="undo(true)"
          >
            ↷
          </button>
          <select aria-label="字号" v-model.number="size">
            <option v-for="n in [14, 16, 18, 20, 24]" :key="n" :value="n">
              {{ n }} px
            </option>
          </select>
          <select aria-label="行距" v-model.number="spacing">
            <option value="1.55">紧凑</option>
            <option value="1.95">标准</option>
            <option value="2.4">宽松</option>
          </select>
          <button @click="find ? (find = false) : showFind()">查找</button>
          <button @click="focus = !focus">
            {{ focus ? "退出专注" : "专注" }}
          </button>
          <button @click="!focus && right ? (right = false) : showSide(diff)">
            {{ right && !focus ? "收起侧栏" : "参考与对比" }}
          </button>
        </div>
        <div v-if="find" class="writing-tools finder">
          <input
            ref="findBox"
            v-model="query"
            placeholder="查找内容"
            @keydown.enter.prevent="go($event.shiftKey)"
          />
          <small>{{ matches.length }} 处</small>
          <button aria-label="上一处" @click="go(true)">↑</button
          ><button aria-label="下一处" @click="go()">↓</button>
          <input v-model="replacement" placeholder="替换为" />
          <button :disabled="!matches.length || busy" @click="replace">
            替换
          </button>
          <button
            :disabled="!matches.length || busy"
            @click="change(text.split(query).join(replacement))"
          >
            全部替换
          </button>
          <button aria-label="关闭查找" @click="find = false">✕</button>
        </div>
        <div
          class="paper"
          :style="{ fontSize: size + 'px', lineHeight: spacing }"
        >
          <h2>{{ active.label }}</h2>
          <div class="paper-mirror" ref="mirror" aria-hidden="true"></div>
          <textarea
            ref="area"
            :value="text"
            :aria-label="active.label + '正文'"
            spellcheck="false"
            :disabled="busy || restore"
            placeholder="开始编辑…"
            @input="change(($event.target as HTMLTextAreaElement).value)"
            @keyup="remember"
            @click="remember"
            @select="remember"
            @scroll="remember"
          />
        </div>
        <footer>
          <span>{{ text.length.toLocaleString() }} 字符　{{ position }}</span
          ><span>Ctrl + S 保存</span>
        </footer>
      </section>
      <aside v-if="!focus && right" class="reference">
        <div class="writing-tools">
          <button :class="{ chosen: !diff }" @click="diff = false">
            {{ role ? "字段参考" : "聊天记录" }}
          </button>
          <button :class="{ chosen: diff }" @click="diff = true">
            修改对比
          </button>
          <button v-if="!conflict" aria-label="收起参考" @click="right = false">
            ✕
          </button>
        </div>
        <template v-if="conflict">
          <strong>记忆同时被修改，请核对最新内容</strong>
          <pre>{{ props.conflict || "（空）" }}</pre>
          <button @click="emit('resolve', props.conflict!)">
            采用最新记忆
          </button>
          <button @click="emit('resolve', text)">保留当前编辑，稍后保存</button>
        </template>
        <template v-else-if="diff">
          <p v-if="!changes.length">此字段暂无修改</p>
          <template v-for="(c, i) in changes" :key="i">
            <small>原文第 {{ c.start + 1 }} 行</small>
            <pre class="minus" v-if="c.end > c.start">
− {{ baseLines.slice(c.start, c.end).join("\n") }}</pre
            >
            <pre class="plus" v-if="c.lines.length">
＋ {{ c.lines.join("\n") }}</pre
            >
          </template>
        </template>
        <template v-else-if="role">
          <select v-model="other" class="editor-input" aria-label="参考字段">
            <option
              v-for="f in fields.filter((x) => x.key !== key)"
              :value="f.key"
              :key="f.key"
            >
              {{ f.label }}
            </option>
          </select>
          <pre>{{
            fields.find((f) => f.key === other)?.text || "该字段为空"
          }}</pre>
        </template>
        <template v-else>
          <small v-if="!quotes.length">暂无可引用的聊天文字</small>
          <article v-for="m in quotes" :key="m.id">
            <small>{{ m.from }}</small>
            <pre>{{ m.value }}</pre>
            <button
              :disabled="busy || restore"
              @click="insert(m.from + '：' + m.value + '\n')"
            >
              引用
            </button>
          </article>
        </template>
      </aside>
    </div>
  </section>
</template>
