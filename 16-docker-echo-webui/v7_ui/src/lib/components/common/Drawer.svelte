<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { Snippet } from 'svelte';
	import { fly } from 'svelte/transition';
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		show = $bindable(false),
		side = 'bottom',
		title = '',
		closeLabel = '',
		onClose,
		children
	}: {
		show?: boolean;
		side?: 'left' | 'right' | 'bottom';
		title?: string;
		closeLabel?: string;
		onClose?: () => void;
		children?: Snippet;
	} = $props();

	const close = () => {
		show = false;
		onClose?.();
	};

	const positionClass = $derived(
		side === 'left'
			? 'inset-y-0 left-0 h-full w-72 max-w-[85vw]'
			: side === 'right'
				? 'inset-y-0 right-0 h-full w-80 max-w-[90vw]'
				: 'inset-x-0 bottom-0 max-h-[85dvh] w-full rounded-t-2xl'
	);

	const flyParams = $derived(
		side === 'left' ? { x: -240, duration: 180 } : side === 'right' ? { x: 240, duration: 180 } : { y: 240, duration: 180 }
	);
</script>

<svelte:window
	onkeydown={(e) => {
		if (show && e.key === 'Escape') {
			e.preventDefault();
			close();
		}
	}}
/>

{#if show}
	<div class="fixed inset-0 z-[120]">
		<button
			type="button"
			aria-label={closeLabel || undefined}
			onclick={close}
			class="absolute inset-0 bg-black/40 backdrop-blur-[1px]"
		></button>
		<div
			role="dialog"
			aria-modal="true"
			transition:fly={flyParams}
			class="absolute flex flex-col border-gray-200 bg-white shadow-xl dark:border-gray-800 dark:bg-gray-900 {positionClass} {side === 'left' ? 'border-r' : side === 'right' ? 'border-l' : 'border-t'}"
		>
			{#if title}
				<div class="flex items-center justify-between border-b border-gray-200 px-4 py-3 dark:border-gray-800">
					<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">{title}</h2>
					<button
						type="button"
						aria-label={closeLabel || undefined}
						onclick={close}
						class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 hover:text-gray-900 dark:hover:bg-gray-800 dark:hover:text-gray-100"
					>
						<Icon name="x" className="size-4" />
					</button>
				</div>
			{/if}
			<div class="min-h-0 flex-1 overflow-y-auto p-3">
				{@render children?.()}
			</div>
		</div>
	</div>
{/if}
