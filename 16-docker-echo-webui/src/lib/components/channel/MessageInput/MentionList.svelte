<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import i18n from '$lib/i18n';
	import {
		getChannelMentionCandidates,
		mentionAttributes,
		normalizeMentionText,
		type ChannelMentionCandidateOptions,
		type MentionItem
	} from '$lib/utils/channelMentions';

	let {
		token = '',
		channelId = '',
		active = false,
		query = '',
		options = { users: false, models: [], channels: [] },
		onSelect
	}: {
		token?: string;
		channelId?: string;
		active?: boolean;
		query?: string;
		options?: ChannelMentionCandidateOptions;
		onSelect: (item: MentionItem & { attrs: ReturnType<typeof mentionAttributes> }) => void;
	} = $props();

	let candidates = $state<MentionItem[]>([]);
	let selectedIndex = $state(0);

	$effect(() => {
		if (!active || !channelId) {
			candidates = [];
			return;
		}
		let cancelled = false;
		const trimmed = query.trim();
		void getChannelMentionCandidates(token, channelId, trimmed ? [trimmed] : [], options)
			.then((items) => {
				if (cancelled) return;
				const needle = normalizeMentionText(trimmed);
				candidates = needle
					? items.filter(
							(item) =>
								normalizeMentionText(item.label).includes(needle) ||
								normalizeMentionText(item.id).includes(needle)
						)
					: items;
				selectedIndex = 0;
			})
			.catch(() => {
				if (!cancelled) candidates = [];
			});
		return () => {
			cancelled = true;
		};
	});

	export function handleKeydown(event: KeyboardEvent): boolean {
		if (!active || candidates.length === 0) return false;
		if (event.key === 'ArrowDown') {
			event.preventDefault();
			selectedIndex = (selectedIndex + 1) % candidates.length;
			return true;
		}
		if (event.key === 'ArrowUp') {
			event.preventDefault();
			selectedIndex = (selectedIndex - 1 + candidates.length) % candidates.length;
			return true;
		}
		if (event.key === 'Enter' || event.key === 'Tab') {
			event.preventDefault();
			const item = candidates[selectedIndex];
			if (item) {
				onSelect({ ...item, attrs: mentionAttributes(item) });
				return true;
			}
		}
		return false;
	}
</script>

{#if active && channelId && candidates.length > 0}
	<div
		role="listbox"
		aria-label={$i18n.t('echo.channels.mentions', { defaultValue: 'Mentions' })}
		class="z-50 max-h-56 w-64 overflow-y-auto rounded-xl border border-gray-200 bg-white p-1 shadow-lg dark:border-gray-700 dark:bg-gray-900"
	>
		{#each candidates as item, idx (`${item.type}:${item.id}`)}
			<button
				type="button"
				role="option"
				aria-selected={idx === selectedIndex}
				data-selected={idx === selectedIndex}
				onclick={() => onSelect({ ...item, attrs: mentionAttributes(item) })}
				class="flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition {idx === selectedIndex
					? 'bg-gray-100 text-gray-900 dark:bg-gray-800 dark:text-gray-100'
					: 'text-gray-700 hover:bg-gray-50 dark:text-gray-300 dark:hover:bg-gray-800/60'}"
			>
				<span class="truncate font-medium">
					{item.type === 'channel' ? '#' : '@'}{item.label}
				</span>
				<span class="shrink-0 text-[10px] uppercase text-gray-400">{item.type}</span>
			</button>
		{/each}
	</div>
{/if}
