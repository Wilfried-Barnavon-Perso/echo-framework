<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import {
		deleteSharedChatById,
		getSharedChats,
		type SharedChatItem
	} from '$lib/apis/chats';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		show = $bindable(false)
	}: {
		show?: boolean;
	} = $props();

	let items = $state<SharedChatItem[]>([]);
	let loading = $state(false);

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const load = async () => {
		loading = true;
		try {
			items = await getSharedChats(getToken());
		} catch {
			items = [];
		} finally {
			loading = false;
		}
	};

	const revoke = async (chatId: string) => {
		await deleteSharedChatById(getToken(), chatId);
		await load();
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
			class="flex max-h-[80dvh] w-full max-w-xl flex-col rounded-2xl border border-gray-200 bg-white p-4 shadow-xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-3 flex items-center justify-between">
				<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{$i18n.t('echo.shell.modals.shared_chats_title')}
				</h2>
				<button
					type="button"
					aria-label={$i18n.t('echo.shell.common.dismiss')}
					onclick={() => (show = false)}
					class="rounded-lg p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>

			<div class="min-h-0 flex-1 overflow-y-auto">
				{#if loading}
					<p class="py-6 text-center text-xs text-gray-500">{$i18n.t('echo.shell.common.loading')}</p>
				{:else if items.length === 0}
					<p class="py-6 text-center text-xs text-gray-500">{$i18n.t('echo.shell.modals.empty_shared')}</p>
				{:else}
					<ul class="flex flex-col gap-1">
						{#each items as item (item.id)}
							<li class="flex items-center justify-between gap-2 rounded-lg border border-gray-200/70 px-3 py-2 text-xs dark:border-gray-800">
								<a
									href={`/s/${encodeURIComponent(item.id)}`}
									class="flex min-w-0 flex-1 items-center gap-1.5 truncate hover:underline"
								>
									<Icon name="link" className="size-3.5 shrink-0 text-gray-400" />
									<span class="truncate">{item.title || item.chat_id || item.id}</span>
								</a>
								<button
									type="button"
									onclick={() => void revoke(item.chat_id)}
									class="rounded-md border border-red-200 px-2 py-1 text-[0.7rem] text-red-600 hover:bg-red-50 dark:border-red-900/50 dark:text-red-400 dark:hover:bg-red-950/40"
								>
									{$i18n.t('echo.shell.modals.revoke_share')}
								</button>
							</li>
						{/each}
					</ul>
				{/if}
			</div>
		</div>
	</div>
{/if}
