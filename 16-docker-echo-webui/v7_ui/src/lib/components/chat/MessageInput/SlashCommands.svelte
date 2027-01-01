<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onMount } from 'svelte';
	import i18n from '$lib/i18n';
	import { getEchoSlashCommands, getEchoToken, type EchoSlashCommandItem } from '$lib/apis/echo';

	export interface SlashOption {
		id: string;
		label: string;
		hint: string;
		description: string;
		type: 'echo_command' | 'builtin';
		disabled?: boolean;
		data?: EchoSlashCommandItem;
	}

	let {
		query = '',
		filteredItems = $bindable<SlashOption[]>([]),
		canTemporary = false,
		temporaryEnabled = false,
		canFork = false,
		forkDisabled = false,
		canCompact = false,
		compactDisabled = false,
		canSideChat = false,
		onSelect
	}: {
		query?: string;
		filteredItems?: SlashOption[];
		canTemporary?: boolean;
		temporaryEnabled?: boolean;
		canFork?: boolean;
		forkDisabled?: boolean;
		canCompact?: boolean;
		compactDisabled?: boolean;
		canSideChat?: boolean;
		onSelect?: (option: SlashOption) => void;
	} = $props();

	let echoCommands = $state<EchoSlashCommandItem[]>([]);
	let selectedIndex = $state(0);

	onMount(() => {
		const token = getEchoToken();
		if (!token) return;
		void getEchoSlashCommands(token)
			.then((items) => {
				echoCommands = Array.isArray(items) ? items : [];
			})
			.catch(() => {
				echoCommands = [];
			});
	});

	const allOptions = $derived.by<SlashOption[]>(() => {
		const builtins: SlashOption[] = [];
		if (canTemporary) {
			builtins.push({
				id: 'temporary',
				label: '/temporary',
				hint: temporaryEnabled ? 'ON' : 'OFF',
				description: $i18n.t('echo.slash.temporary_tooltip', {
					defaultValue: 'Toggle temporary chat'
				}),
				type: 'builtin'
			});
		}
		if (canFork) {
			builtins.push({
				id: 'fork',
				label: '/fork',
				hint: '/fork',
				description: $i18n.t('echo.slash.fork_tooltip', {
					defaultValue: 'Fork the conversation'
				}),
				type: 'builtin',
				disabled: forkDisabled
			});
		}
		if (canCompact) {
			builtins.push({
				id: 'compact',
				label: '/compact',
				hint: $i18n.t('echo.slash.compact_hint', { defaultValue: 'Compact (> 20%)' }),
				description: $i18n.t('echo.slash.compact_tooltip', {
					defaultValue: 'Compact conversation context'
				}),
				type: 'builtin',
				disabled: compactDisabled
			});
		}
		if (canSideChat) {
			builtins.push({
				id: 'side',
				label: '/side',
				hint: $i18n.t('echo.slash.side_hint', { defaultValue: '/side' }),
				description: $i18n.t('echo.slash.side_tooltip', {
					defaultValue: 'Open a read-only Side-Chat'
				}),
				type: 'builtin'
			});
		}
		builtins.push({
			id: 'settings',
			label: '/settings',
			hint: '/settings',
			description: $i18n.t('echo.slash.settings_tooltip', {
				defaultValue: 'Open settings'
			}),
			type: 'builtin'
		});

		const remote: SlashOption[] = echoCommands.map((cmd) => ({
			id: cmd.id,
			label: cmd.slash.startsWith('/') ? cmd.slash : `/${cmd.slash}`,
			hint: cmd.aliases?.length ? cmd.aliases.join(', ') : '',
			description: cmd.ui_description || '',
			type: 'echo_command',
			data: cmd
		}));

		return [...builtins, ...remote];
	});

	$effect(() => {
		const needle = query.trim().replace(/^\//, '').toLowerCase();
		const next = needle
			? allOptions.filter(
					(opt) =>
						opt.label.toLowerCase().includes(needle) ||
						opt.id.toLowerCase().includes(needle) ||
						opt.hint.toLowerCase().includes(needle) ||
						opt.description.toLowerCase().includes(needle)
				)
			: allOptions;
		filteredItems = next;
		if (selectedIndex >= next.length) selectedIndex = 0;
	});

	export function selectUp(): void {
		if (filteredItems.length === 0) return;
		selectedIndex = (selectedIndex - 1 + filteredItems.length) % filteredItems.length;
	}

	export function selectDown(): void {
		if (filteredItems.length === 0) return;
		selectedIndex = (selectedIndex + 1) % filteredItems.length;
	}

	export function select(): void {
		const item = filteredItems[selectedIndex];
		if (item && !item.disabled) {
			onSelect?.(item);
		}
	}
</script>

{#if filteredItems.length > 0}
	<div class="flex flex-col gap-0.5 p-1">
		<div class="px-2 py-1 text-[10px] font-semibold uppercase tracking-wide text-gray-400">
			{$i18n.t('echo.slash.echo_commands', { defaultValue: 'Écho Commands' })}
		</div>
		{#each filteredItems as item, idx (`${item.type}:${item.id}`)}
			<button
				type="button"
				disabled={item.disabled}
				data-selected={idx === selectedIndex}
				onclick={() => !item.disabled && onSelect?.(item)}
				class="flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-left text-xs transition disabled:opacity-40 {idx === selectedIndex
					? 'bg-gray-100 text-gray-900 dark:bg-gray-800 dark:text-gray-100'
					: 'text-gray-700 hover:bg-gray-50 dark:text-gray-300 dark:hover:bg-gray-800/60'}"
			>
				<div class="min-w-0 flex-1">
					<div class="truncate font-medium">{item.label}</div>
					{#if item.description}
						<div class="truncate text-[10px] text-gray-500 dark:text-gray-400">
							{item.description}
						</div>
					{/if}
				</div>
				{#if item.hint}
					<span class="shrink-0 text-[10px] text-gray-400">{item.hint}</span>
				{/if}
			</button>
		{/each}
	</div>
{/if}
