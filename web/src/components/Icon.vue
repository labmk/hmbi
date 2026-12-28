<script setup lang="ts">
// One glyph, aria-hidden. The accessible name belongs on the control that
// holds it (blocks/ui.md, Iconography), never on the picture.
import { computed } from "vue";
import { glyph } from "../icons";

const props = withDefaults(defineProps<{ name: string; size?: number }>(), { size: 22 });
const svg = computed(() => glyph(props.name, props.size));
</script>

<template>
  <span class="icon" v-html="svg"></span>
</template>

<style scoped>
.icon { display: inline-flex; flex: none; line-height: 0; }
</style>
