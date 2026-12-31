<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { WEBUI_BUILD_CHANNEL, WEBUI_BUILD_HASH, WEBUI_VERSION } from '$lib/constants';

	let { compact = false }: { compact?: boolean } = $props();
	const shortHash = $derived(WEBUI_BUILD_HASH ? WEBUI_BUILD_HASH.slice(0, 8) : '');
</script>

<span class="font-mono text-[11px] text-gray-500 dark:text-gray-400">
	v{WEBUI_VERSION}{#if !compact && shortHash} · {shortHash}{/if}{#if !compact && WEBUI_BUILD_CHANNEL && WEBUI_BUILD_CHANNEL !== 'unknown'} ({WEBUI_BUILD_CHANNEL}){/if}
</span>
