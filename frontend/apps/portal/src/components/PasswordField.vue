<script setup lang="ts">
import { computed } from 'vue';

/**
 * 带标签的密码输入框：出错时标红、把说明关联到输入框并播报。
 * @example <PasswordField id="password-next" v-model="next" :label="t('auth.newPassword')" autocomplete="new-password" :error="errors.next" />
 */
defineOptions({ name: 'PasswordField' });

const props = withDefaults(
  defineProps<{
    id: string;
    label: string;
    autocomplete: 'current-password' | 'new-password';
    error?: string;
    minlength?: number;
    maxlength?: number;
  }>(),
  { error: '', minlength: undefined, maxlength: undefined },
);

const model = defineModel<string>({ required: true });

const emit = defineEmits<{
  input: [];
  blur: [];
}>();

const errorId = computed(() => `${props.id}-error`);
</script>

<template>
  <div>
    <label class="portal-label" :for="id">{{ label }}</label>
    <input
      :id="id"
      v-model="model"
      class="portal-input"
      type="password"
      :autocomplete="autocomplete"
      :minlength="minlength"
      :maxlength="maxlength"
      :aria-invalid="error ? 'true' : undefined"
      :aria-describedby="error ? errorId : undefined"
      @input="emit('input')"
      @blur="emit('blur')"
    />
    <div aria-live="polite">
      <p v-if="error" :id="errorId" class="portal-error">{{ error }}</p>
    </div>
  </div>
</template>
