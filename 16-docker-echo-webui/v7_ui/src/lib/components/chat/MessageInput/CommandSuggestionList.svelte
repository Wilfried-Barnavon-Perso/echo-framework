<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import SlashCommands, { type SlashOption } from './SlashCommands.svelte';

	let {
		query = '',
		canTemporary = false,
		temporaryEnabled = false,
		canFork = false,
		forkDisabled = false,
		canCompact = false,
		compactDisabled = false,
		canSideChat = false,
		onCommand,
		onTemporary,
		onFork,
		onCompact,
		onSideChat,
		onSettings
	}: {
		query?: string;
		canTemporary?: boolean;
		temporaryEnabled?: boolean;
		canFork?: boolean;
		forkDisabled?: boolean;
		canCompact?: boolean;
		compactDisabled?: boolean;
		canSideChat?: boolean;
		onCommand?: (payload: { id: string; label: string; type: 'echo_command' }) => void;
		onTemporary?: () => void;
		onFork?: () => void;
		onCompact?: () => void;
		onSideChat?: () => void;
		onSettings?: () => void;
	} = $props();

	let slashRef = $state<ReturnType<typeof SlashCommands> | null>(null);
	let filteredItems = $state<SlashOption[]>([]);

	function handleSelect(option: SlashOption) {
		if (option.type === 'echo_command' && option.data) {
			const cleanLabel = String(option.data.slash || option.data.id).replace(/^\//, '');
			onCommand?.({
				id: `CMD:${option.data.id}|${cleanLabel}`,
				label: cleanLabel,
				type: 'echo_command'
			});
			return;
		}
		if (option.id === 'temporary') onTemporary?.();
		else if (option.id === 'fork') onFork?.();
		else if (option.id === 'compact') onCompact?.();
		else if (option.id === 'side') onSideChat?.();
		else if (option.id === 'settings') onSettings?.();
	}

	export function handleKeydown(event: KeyboardEvent): boolean {
		if (!['ArrowUp', 'ArrowDown', 'Enter', 'Tab', 'Escape'].includes(event.key)) return false;
		if (filteredItems.length === 0) return false;
		if (event.key === 'ArrowUp') {
			event.preventDefault();
			slashRef?.selectUp();
			return true;
		}
		if (event.key === 'ArrowDown') {
			event.preventDefault();
			slashRef?.selectDown();
			return true;
		}
		if (event.key === 'Enter' || event.key === 'Tab') {
			event.preventDefault();
			slashRef?.select();
			return true;
		}
		return event.key === 'Escape';
	}
</script>

<div
	id={filteredItems.length > 0 ? 'suggestions-container' : undefined}
	class="max-h-60 w-72 max-w-[calc(100vw-1rem)] overflow-y-auto rounded-2xl border border-gray-200 bg-white shadow-xl dark:border-gray-700 dark:bg-gray-900 {filteredItems.length > 0
		? ''
		: 'hidden'}"
>
	<SlashCommands
		bind:this={slashRef}
		{query}
		bind:filteredItems
		{canTemporary}
		{temporaryEnabled}
		{canFork}
		{forkDisabled}
		{canCompact}
		{compactDisabled}
		{canSideChat}
		onSelect={handleSelect}
	/>
</div>
