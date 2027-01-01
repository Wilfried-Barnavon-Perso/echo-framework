<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import groupsRaw from '$lib/emoji-groups.json';
	import shortCodesRaw from '$lib/emoji-shortcodes.json';

	const GROUPS = groupsRaw as Record<string, string[]>;
	const SHORTCODES = shortCodesRaw as Record<string, string | string[]>;

	const shortcodeLabel = (hex: string): string => {
		const entry = SHORTCODES[hex];
		if (!entry) return hex;
		return Array.isArray(entry) ? entry.join(', ') : entry;
	};

	let {
		searchPlaceholder = '',
		onSelect
	}: {
		searchPlaceholder?: string;
		onSelect?: (shortCode: string, emoji: string) => void;
	} = $props();

	let query = $state('');
	let activeGroup = $state(Object.keys(GROUPS)[0] ?? '');

	const toEmoji = (hex: string): string => {
		try {
			return String.fromCodePoint(...hex.split('-').map((p) => Number.parseInt(p, 16)));
		} catch {
			return hex;
		}
	};

	const visibleHexes = $derived.by(() => {
		const q = query.trim().toLowerCase();
		if (!q) {
			return (GROUPS[activeGroup] ?? []).slice(0, 96);
		}
		const matches: string[] = [];
		for (const list of Object.values(GROUPS)) {
			for (const hex of list) {
				const name = shortcodeLabel(hex).toLowerCase();
				if (name.includes(q) || hex.toLowerCase().includes(q)) {
					matches.push(hex);
					if (matches.length >= 96) return matches;
				}
			}
		}
		return matches;
	});
</script>

<div class="w-64 rounded-xl border border-gray-200 bg-white p-2 shadow-lg dark:border-gray-700 dark:bg-gray-900">
	<input
		id="echo-lib-components-common-emojipicker-1"
		name="echo-lib-components-common-emojipicker-1"
		type="search"
		bind:value={query}
		placeholder={searchPlaceholder}
		class="mb-2 w-full rounded-lg border border-gray-200 bg-gray-50 px-2 py-1 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-800 dark:text-gray-100"
	/>
	{#if !query.trim()}
		<div class="mb-2 flex gap-1 overflow-x-auto pb-1">
			{#each Object.keys(GROUPS) as group (group)}
				<button
					type="button"
					onclick={() => (activeGroup = group)}
					class="shrink-0 rounded-md px-2 py-0.5 text-[0.65rem] font-medium transition {activeGroup === group
						? 'bg-gray-900 text-white dark:bg-gray-100 dark:text-gray-900'
						: 'text-gray-500 hover:bg-gray-100 dark:text-gray-400 dark:hover:bg-gray-800'}"
				>
					{group.split(' ')[0]}
				</button>
			{/each}
		</div>
	{/if}
	<div class="grid max-h-48 grid-cols-8 gap-1 overflow-y-auto">
		{#each visibleHexes as hex (hex)}
			{@const glyph = toEmoji(hex)}
			<button
				type="button"
				title={shortcodeLabel(hex)}
				onclick={() => onSelect?.(hex, glyph)}
				class="flex size-7 items-center justify-center rounded-md text-base hover:bg-gray-100 dark:hover:bg-gray-800"
			>
				{glyph}
			</button>
		{/each}
	</div>
</div>
