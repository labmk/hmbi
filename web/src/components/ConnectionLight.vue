<script setup lang="ts">
// The house connection light (hmkit ui/netdot.js + netdot.css, vendored
// byte-identical). It builds its own glyph; placement is ours. /api/ping is
// unauthenticated so it works on the sign-in screen, and the service worker
// never answers /api/ from a cache, so the light cannot read a stale reply.
import { onMounted, onUnmounted, ref } from "vue";
import { BASE } from "../base";
import t from "../i18n";
// @ts-ignore - plain ES module
import { mount } from "../vendor/netdot.js";

const el = ref<HTMLElement | null>(null);
let stop: (() => void) | null = null;

onMounted(() => {
  stop = mount({
    el: el.value,
    ping: BASE + "/api/ping",
    labels: { offline: t("net.offline"), rtt: t("net.rtt") },
  });
});
onUnmounted(() => stop?.());
</script>

<template>
  <div ref="el" class="netdot" hidden></div>
</template>
