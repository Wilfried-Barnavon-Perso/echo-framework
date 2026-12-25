<!-- Copyright (c) 2025-2026 Wilfried BARNAVON -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- version: 6.62.6.1 -->
<script lang="ts">
	import { echoCloneHud } from '$lib/stores/echo';

	function blockEvent(e: Event): void {
		if ($echoCloneHud?.active) {
			e.stopPropagation();
			e.preventDefault();
		}
	}
</script>

<svelte:window on:keydown|capture={blockEvent} />

{#if $echoCloneHud?.active}
	<div
		class="fixed inset-0 z-[999999] bg-slate-950/75 backdrop-blur-sm flex items-center justify-center cursor-wait"
		role="presentation"
		on:click|stopPropagation|preventDefault={blockEvent}
		on:mousedown|stopPropagation|preventDefault={blockEvent}
		on:mouseup|stopPropagation|preventDefault={blockEvent}
	>
		<div
			class="bg-slate-900/95 backdrop-blur-md p-5 rounded-xl text-white border border-cyan-400/40 text-center min-w-[340px] max-w-[420px] shadow-2xl"
			role="status"
			aria-live="polite"
			aria-busy="true"
		>
			<div class="text-sm font-semibold text-white mb-3">
				{$echoCloneHud.title}
			</div>
			<div class="w-full h-2 bg-slate-800 rounded-full overflow-hidden mb-2.5">
				<div
					class="h-full bg-cyan-400 transition-all duration-200"
					style="width: {Math.max(0, Math.min(100, $echoCloneHud.progress))}%"
				></div>
			</div>
			<div class="text-xs text-slate-300">
				{$echoCloneHud.step}
			</div>
		</div>
	</div>
{/if}
