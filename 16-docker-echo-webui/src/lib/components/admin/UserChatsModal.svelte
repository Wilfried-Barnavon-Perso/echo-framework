<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { getUserChatsByAdmin } from '$lib/apis/admin';
	import type { ChatListItem } from '$lib/types';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		show = $bindable(false),
		userId = '',
		userName = ''
	}: {
		show?: boolean;
		userId?: string;
		userName?: string;
	} = $props();

	let chats = $state<ChatListItem[]>([]);
	let loading = $state(false);

	$effect(() => {
		if (!show || !userId) return;
		loading = true;
		const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
		void getUserChatsByAdmin(token, userId)
			.then((res) => {
				chats = Array.isArray(res) ? res : [];
			})
			.catch(() => {
				chats = [];
			})
			.finally(() => {
				loading = false;
			});
	});
</script>

{#if show}
	<div class="fixed inset-0 z-[160] flex items-center justify-center bg-black/55 p-4">
		<div
			role="dialog"
			aria-modal="true"
			class="flex max-h-[80dvh] w-full max-w-xl flex-col rounded-2xl border border-gray-200 bg-white p-4 shadow-xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-3 flex items-center justify-between gap-2">
				<h2 class="truncate text-sm font-semibold text-gray-900 dark:text-gray-100">
					{$i18n.t('echo.admin.user_chats_title', { defaultValue: 'Conversations' })} — {userName || userId}
				</h2>
				<button
					type="button"
					aria-label={$i18n.t('echo.shell.common.dismiss', { defaultValue: 'Fermer' })}
					onclick={() => (show = false)}
					class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>
			<div class="min-h-0 flex-1 overflow-y-auto text-xs">
				{#if loading}
					<p class="py-6 text-center text-gray-500">{$i18n.t('echo.shell.common.loading', { defaultValue: 'Chargement…' })}</p>
				{:else if chats.length === 0}
					<p class="py-6 text-center text-gray-500">{$i18n.t('echo.admin.user_chats_empty', { defaultValue: 'Aucune conversation.' })}</p>
				{:else}
					<ul class="divide-y divide-gray-200/70 rounded-xl border border-gray-200/80 dark:divide-gray-800 dark:border-gray-800">
						{#each chats as item (item.id)}
							<li class="flex items-center justify-between gap-2 px-3 py-2">
								<span class="min-w-0 flex-1 truncate font-medium">{item.title || item.id}</span>
								{#if item.updated_at}
									<span class="shrink-0 text-[11px] text-gray-400">
										{new Date(item.updated_at * 1000).toLocaleDateString()}
									</span>
								{/if}
							</li>
						{/each}
					</ul>
				{/if}
			</div>
		</div>
	</div>
{/if}
