<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { goto } from '$app/navigation';
	import {
		archiveAllChats,
		deleteChatById,
		getArchivedChatList,
		importChats,
		unarchiveAllChats
	} from '$lib/apis/chats';
	import type { ChatListItem } from '$lib/types';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		show = $bindable(false)
	}: {
		show?: boolean;
	} = $props();

	let items = $state<ChatListItem[]>([]);
	let loading = $state(false);
	let fileInput = $state<HTMLInputElement | null>(null);

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const load = async () => {
		loading = true;
		try {
			items = await getArchivedChatList(getToken(), 1);
		} catch {
			items = [];
		} finally {
			loading = false;
		}
	};

	const handleImport = async (e: Event) => {
		const input = e.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		if (!file) return;
		try {
			const text = await file.text();
			const parsed = JSON.parse(text);
			const list = Array.isArray(parsed) ? parsed : [parsed];
			await importChats(getToken(), list);
			await load();
		} finally {
			input.value = '';
		}
	};

	$effect(() => {
		if (show) void load();
	});
</script>

{#if show}
	<div class="fixed inset-0 z-[150] flex items-center justify-center bg-black/50 p-4">
		<div
			role="dialog"
			aria-modal="true"
			class="flex max-h-[80dvh] w-full max-w-2xl flex-col rounded-2xl border border-gray-200 bg-white p-4 shadow-xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-3 flex items-center justify-between gap-2">
				<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{$i18n.t('echo.shell.modals.chats_title')}
				</h2>
				<div class="flex items-center gap-1.5">
					<button
						type="button"
						onclick={() => fileInput?.click()}
						class="rounded-lg border border-gray-200 px-2.5 py-1 text-xs hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
					>
						{$i18n.t('echo.shell.modals.import_chats')}
					</button>
					<input
		id="echo-lib-components-layout-modals-chatsmodal-1"
		name="echo-lib-components-layout-modals-chatsmodal-1" bind:this={fileInput} type="file" accept=".json,application/json" onchange={(e) => void handleImport(e)} class="hidden" />
					<button
						type="button"
						onclick={() => void archiveAllChats(getToken()).then(load)}
						class="rounded-lg border border-gray-200 px-2.5 py-1 text-xs hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
					>
						{$i18n.t('echo.shell.modals.archive_all')}
					</button>
					<button
						type="button"
						onclick={() => void unarchiveAllChats(getToken()).then(load)}
						class="rounded-lg border border-gray-200 px-2.5 py-1 text-xs hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
					>
						{$i18n.t('echo.shell.modals.unarchive_all')}
					</button>
					<button
						type="button"
						aria-label={$i18n.t('echo.shell.common.dismiss')}
						onclick={() => (show = false)}
						class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
					>
						<Icon name="x" className="size-4" />
					</button>
				</div>
			</div>

			<div class="min-h-0 flex-1 overflow-y-auto">
				{#if loading}
					<p class="py-6 text-center text-xs text-gray-500">{$i18n.t('echo.shell.common.loading')}</p>
				{:else if items.length === 0}
					<p class="py-6 text-center text-xs text-gray-500">{$i18n.t('echo.shell.modals.empty_chats')}</p>
				{:else}
					<ul class="flex flex-col gap-1">
						{#each items as item (item.id)}
							<li class="flex items-center justify-between gap-2 rounded-lg border border-gray-200/70 px-3 py-2 text-xs dark:border-gray-800">
								<button
									type="button"
									onclick={() => {
										show = false;
										void goto(`/c/${encodeURIComponent(item.id)}`);
									}}
									class="min-w-0 flex-1 truncate text-left font-medium hover:underline"
								>
									{item.title || item.id}
								</button>
								<button
									type="button"
									aria-label={$i18n.t('echo.shell.chat_menu.delete')}
									onclick={() => void deleteChatById(getToken(), item.id).then(load)}
									class="rounded p-1 text-gray-400 hover:bg-red-50 hover:text-red-600 dark:hover:bg-red-950/40"
								>
									<Icon name="trash" className="size-3.5" />
								</button>
							</li>
						{/each}
					</ul>
				{/if}
			</div>
		</div>
	</div>
{/if}
