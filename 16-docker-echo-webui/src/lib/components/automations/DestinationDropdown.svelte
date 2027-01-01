<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onDestroy } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { searchUserChats } from '$lib/apis/chats';
	import type { AutomationTargetType } from '$lib/apis/automations';
	import { user } from '$lib/stores';
	import { echoChannelsList } from '$lib/stores/echo';
	import type { ChatListItem } from '$lib/types';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		targetType = $bindable<AutomationTargetType>('chat'),
		chatId = $bindable<string | null>(null),
		channelId = $bindable<string | null>(null),
		chatTitle = $bindable(''),
		idPrefix = 'automation-dest'
	}: {
		targetType?: AutomationTargetType;
		chatId?: string | null;
		channelId?: string | null;
		chatTitle?: string;
		idPrefix?: string;
	} = $props();

	let chatQuery = $state('');
	let chatResults = $state<ChatListItem[]>([]);
	let timer: ReturnType<typeof setTimeout> | null = null;

	const masterChannels = $derived(
		$echoChannelsList.filter((c) => Boolean($user?.id) && c.master_uid === $user?.id)
	);

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const runChatSearch = async (term: string) => {
		const cleaned = term.trim();
		if (!cleaned) {
			chatResults = [];
			return;
		}
		try {
			chatResults = await searchUserChats(getToken(), cleaned, { page: 1 });
		} catch {
			chatResults = [];
		}
	};

	const scheduleSearch = () => {
		if (timer) clearTimeout(timer);
		timer = setTimeout(() => void runChatSearch(chatQuery), 250);
	};

	const handleTypeChange = (next: AutomationTargetType) => {
		targetType = next;
		if (next === 'chat') {
			chatId = null;
			channelId = null;
			chatTitle = '';
		} else if (next === 'channel') {
			chatId = null;
			chatTitle = '';
			if (!channelId && masterChannels[0]) {
				channelId = masterChannels[0].channel_id;
			}
		} else {
			channelId = null;
		}
	};

	onDestroy(() => {
		if (timer) clearTimeout(timer);
	});
</script>

<div class="flex flex-col gap-2 text-xs">
	<label for="{idPrefix}-type" class="font-medium text-gray-700 dark:text-gray-300">
		{$i18n.t('echo.automations.destination_label', { defaultValue: 'Destination' })}
	</label>
	<select
		id="{idPrefix}-type"
		name="{idPrefix}_type"
		value={targetType}
		onchange={(e) => handleTypeChange((e.currentTarget as HTMLSelectElement).value as AutomationTargetType)}
		class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs dark:border-gray-700 dark:bg-gray-950"
	>
		<option value="chat">{$i18n.t('echo.automations.target_new_chat', { defaultValue: 'New chat each run' })}</option>
		<option value="persistent_chat">{$i18n.t('echo.automation.dedicated_chat', { defaultValue: 'Dedicated chat' })}</option>
		<option value="existing_chat">{$i18n.t('echo.automation.existing_chat', { defaultValue: 'Existing chat' })}</option>
		<option value="channel">{$i18n.t('echo.automations.target_channel', { defaultValue: 'Channel (owner only)' })}</option>
	</select>

	{#if targetType === 'existing_chat' || targetType === 'persistent_chat'}
		<div class="flex flex-col gap-1.5">
			{#if chatId}
				<div class="flex items-center justify-between rounded-lg border border-gray-200 bg-gray-50 px-2.5 py-1.5 dark:border-gray-700 dark:bg-gray-800">
					<span class="truncate">{chatTitle || chatId}</span>
					<button
						type="button"
						onclick={() => {
							chatId = null;
							chatTitle = '';
						}}
						class="text-[11px] text-gray-500 hover:text-gray-900 dark:hover:text-gray-100"
					>
						{$i18n.t('echo.common.delete')}
					</button>
				</div>
			{:else if targetType === 'persistent_chat'}
				<p class="text-[11px] text-gray-500">
					{$i18n.t('echo.automation.dedicated_chat_first_run', {
						defaultValue: 'Dedicated chat (created on first run)'
					})}
				</p>
			{/if}

			<input
				id="{idPrefix}-chat-search"
				name="{idPrefix}_chat_search"
				type="search"
				bind:value={chatQuery}
				oninput={scheduleSearch}
				placeholder={$i18n.t('echo.automation.search_chats', { defaultValue: 'Search chats' })}
				class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950"
			/>

			{#if chatResults.length > 0}
				<ul class="max-h-36 overflow-y-auto rounded-lg border border-gray-200 bg-white dark:border-gray-700 dark:bg-gray-900">
					{#each chatResults as item (item.id)}
						<li>
							<button
								type="button"
								onclick={() => {
									chatId = item.id;
									chatTitle = item.title || item.id;
									chatQuery = '';
									chatResults = [];
								}}
								class="block w-full truncate px-2.5 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800"
							>
								{item.title || item.id}
							</button>
						</li>
					{/each}
				</ul>
			{/if}
		</div>
	{:else if targetType === 'channel'}
		{#if masterChannels.length === 0}
			<p class="text-[11px] text-amber-600 dark:text-amber-400">
				{$i18n.t('echo.automations.no_master_channels', {
					defaultValue: 'No owned channels available.'
				})}
			</p>
		{:else}
			<select
				id="{idPrefix}-channel"
				name="{idPrefix}_channel_id"
				value={channelId ?? ''}
				onchange={(e) => (channelId = (e.currentTarget as HTMLSelectElement).value || null)}
				class="rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs dark:border-gray-700 dark:bg-gray-950"
			>
				{#each masterChannels as ch (ch.channel_id)}
					<option value={ch.channel_id}>{ch.title}</option>
				{/each}
			</select>
		{/if}
	{/if}
</div>
