<script setup lang="ts">
import { computed } from "vue";
import type { ApiProfile, ProfileCreate } from "../api";
import { useAiConfigStore } from "../stores/ai-config";
const config = useAiConfigStore();
const draft = defineModel<ProfileCreate>({ required: true });
defineProps<{ selected?: ApiProfile }>();
const options = computed(
  () =>
    config.presets.find((p) => p.provider === draft.value.provider)?.options ??
    [],
);
const protocolNames: Record<string, string> = {
  openai_responses: "Responses",
  openai_chat_completions: "Chat Completions",
  anthropic_messages: "Anthropic Messages",
  gemini_generate_content: "Gemini GenerateContent",
};
function changeProvider() {
  const option = options.value[0];
  if (option) {
    draft.value.protocol = option.protocol;
    draft.value.base_url = option.base_url;
  }
}
function changeProtocol() {
  const option = options.value.find((o) => o.protocol === draft.value.protocol);
  if (option?.base_url) draft.value.base_url = option.base_url;
}
</script>
<template>
  <div class="connection-grid">
    <label class="editor-field"
      ><span>配置名称 *</span
      ><input
        v-model="draft.name"
        class="editor-input"
        required
        maxlength="200"
    /></label>
    <label class="editor-field"
      ><span>服务商 *</span
      ><select
        aria-label="服务商 *"
        v-model="draft.provider"
        class="editor-input"
        @change="changeProvider"
      >
        <option
          v-for="preset in config.presets"
          :key="preset.provider"
          :value="preset.provider"
        >
          {{ preset.name }}
        </option>
      </select></label
    >
    <label class="editor-field"
      ><span>接口协议 *</span
      ><select
        aria-label="接口协议 *"
        v-model="draft.protocol"
        class="editor-input"
        @change="changeProtocol"
      >
        <option
          v-for="option in options"
          :key="option.protocol"
          :value="option.protocol"
        >
          {{ protocolNames[option.protocol] }}
        </option>
      </select></label
    >
    <label class="editor-field"
      ><span>模型名 *</span
      ><input
        v-model="draft.model"
        class="editor-input"
        required
        maxlength="256"
        placeholder="填写服务商提供的模型 ID"
    /></label>
    <label class="editor-field wide"
      ><span>API 基础地址 *</span
      ><input
        aria-label="API 基础地址 *"
        v-model="draft.base_url"
        class="editor-input"
        type="url"
        required
        maxlength="2048"
        autocomplete="off"
      /><small
        >填写服务地址，不含密钥、查询参数或完整生成接口路径。</small
      ></label
    >
    <label class="editor-field wide"
      ><span>API 密钥{{ selected ? "（留空保留原密钥）" : " *" }}</span
      ><input
        :aria-label="selected ? 'API 密钥（留空保留原密钥）' : 'API 密钥 *'"
        v-model="draft.api_key"
        class="editor-input"
        type="password"
        :required="!selected"
        maxlength="8192"
        autocomplete="new-password"
        spellcheck="false"
      /><small v-if="selected">{{
        selected.key_readable ? "密钥已配置" : "密钥无法读取，请重新填写"
      }}</small></label
    >
    <template v-if="draft.protocol === 'anthropic_messages'"
      ><label class="editor-field"
        ><span>Anthropic API 版本 *</span
        ><input
          v-model="draft.anthropic_version"
          class="editor-input"
          required
          pattern="[0-9]{4}-[0-9]{2}-[0-9]{2}" /></label
      ><label class="editor-field"
        ><span>工作空间 ID（可选）</span
        ><input
          v-model="draft.workspace_id"
          class="editor-input"
          maxlength="200" /></label
    ></template>
  </div>
  <details :open="!!draft.speech_model || draft.speech_protocol !== 'auto'">
    <summary>语音接口与模型</summary>
    <div class="connection-grid">
      <label class="editor-field"
        ><span>语音接口</span>
        <select
          v-model="draft.speech_protocol"
          class="editor-input"
          aria-label="语音接口"
        >
          <option value="auto">跟随 API 协议</option>
          <option value="openai_speech">OpenAI 兼容语音</option>
          <option value="gemini_generate_content">Gemini 原生语音</option>
        </select>
      </label>
      <label class="editor-field"
        ><span>语音模型</span>
        <input
          v-model="draft.speech_model"
          class="editor-input"
          maxlength="256"
          placeholder="留空使用上方模型"
        />
        <small
          >沿用此配置的地址和密钥。语音测试通过后自动可用，音色在角色卡中设置。</small
        >
        <small v-if="selected?.verification?.speech?.message">{{
          selected.verification.speech.message
        }}</small>
      </label>
    </div>
  </details>
</template>
