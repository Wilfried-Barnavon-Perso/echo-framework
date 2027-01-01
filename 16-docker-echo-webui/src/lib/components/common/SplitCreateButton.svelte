<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import Icon from '$lib/components/icons/Icon.svelte';

	interface SecondaryAction {
		id: string;
		label: string;
		onclick: () => void;
	}

	let {
		label = '',
		actions = [],
		onPrimary
	}: {
		label?: string;
		actions?: SecondaryAction[];
		onPrimary?: () => void;
	} = $props();

	let menuOpen = $state(false);
</script>

<div class="relative inline-flex items-stretch rounded-lg border border-gray-200 bg-white dark:border-gray-700 dark:bg-gray-900">
	<button
		type="button"
		onclick={() => onPrimary?.()}
		class="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-medium text-gray-900 hover:bg-gray-50 dark:text-gray-100 dark:hover:bg-gray-800 {actions.length > 0 ? 'rounded-l-lg' : 'rounded-lg'}"
	>
		<Icon name="plus" className="size-3.5" />
		<span>{label}</span>
	</button>
	{#if actions.length > 0}
		<button
			type="button"
			aria-haspopup="menu"
			aria-expanded={menuOpen}
			onclick={() => (menuOpen = !menuOpen)}
			class="rounded-r-lg border-l border-gray-200 px-1.5 text-gray-600 hover:bg-gray-50 dark:border-gray-700 dark:text-gray-300 dark:hover:bg-gray-800"
		>
			<Icon name="chevron-down" className="size-3.5" />
		</button>
		{#if menuOpen}
			<div
				role="menu"
				class="absolute right-0 top-full z-40 mt-1 min-w-40 rounded-lg border border-gray-200 bg-white p-1 shadow-lg dark:border-gray-700 dark:bg-gray-900"
			>
				{#each actions as act (act.id)}
					<button
						type="button"
						role="menuitem"
						onclick={() => {
							menuOpen = false;
							act.onclick();
						}}
						class="flex w-full items-center rounded-md px-2 py-1.5 text-left text-xs text-gray-800 hover:bg-gray-100 dark:text-gray-200 dark:hover:bg-gray-800"
					>
						{act.label}
					</button>
				{/each}
			</div>
		{/if}
	{/if}
</div>
