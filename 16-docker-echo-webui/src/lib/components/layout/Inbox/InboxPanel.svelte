<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onDestroy, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { goto } from '$app/navigation';
	import {
		clearInboxState,
		inboxItems,
		inboxLoading,
		inboxNextCursor,
		inboxOpen,
		loadMoreInbox,
		markInboxOpened,
		refreshInbox,
		refreshInboxCount,
		removeInboxItem
	} from '$lib/stores/inbox';
	import { markInboxNotificationRead } from '$lib/apis/notifications/inbox';
	import { onEchoWmConnected, subscribeEchoWmEvents } from '$lib/stores/echo';
	import { resolveInboxRoute } from '$lib/utils/inboxRouting';
	import type { InboxNotification } from '$lib/types';
	import dayjs from '$lib/dayjs';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let unsubEvents: (() => void) | null = null;
	let unsubConnected: (() => void) | null = null;

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	const syncInbox = () => {
		const token = getToken();
		void refreshInboxCount(token);
		if ($inboxOpen) {
			void refreshInbox(token);
		}
	};

	const openNotification = async (item: InboxNotification) => {
		const token = getToken();
		if (!item.read) {
			try {
				await markInboxNotificationRead(token, item.id);
				inboxItems.update((list) =>
					list.map((n) => (n.id === item.id ? { ...n, read: true } : n))
				);
			} catch {
				// Best effort.
			}
		}
		const route = resolveInboxRoute(item);
		if (route) {
			inboxOpen.set(false);
			await goto(route.href);
		}
	};

	const formatTime = (ns?: number) => {
		if (!ns || !Number.isFinite(ns)) return '';
		return dayjs(Math.floor(ns / 1_000_000)).fromNow();
	};

	$effect(() => {
		if ($inboxOpen) {
			const token = getToken();
			void refreshInbox(token).then(() => markInboxOpened(token));
		}
	});

	onMount(() => {
		syncInbox();
		unsubEvents = subscribeEchoWmEvents((frame) => {
			if (frame.type === 'echo_notifications_changed') {
				syncInbox();
			}
		});
		unsubConnected = onEchoWmConnected(() => {
			syncInbox();
		});
	});

	onDestroy(() => {
		unsubEvents?.();
		unsubConnected?.();
	});
</script>

<div class="flex h-full flex-col">
	<div class="flex items-center justify-between border-b border-gray-200 px-3 py-2.5 dark:border-gray-800">
		<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
			{$i18n.t('echo.shell.inbox.title')}
		</h2>
		<div class="flex items-center gap-1">
			{#if $inboxItems.length > 0}
				<button
					type="button"
					onclick={() => void clearInboxState(getToken())}
					class="rounded-md px-2 py-1 text-[0.7rem] text-gray-500 hover:bg-gray-100 hover:text-gray-900 dark:hover:bg-gray-800 dark:hover:text-gray-100"
				>
					{$i18n.t('echo.shell.inbox.clear_all')}
				</button>
			{/if}
			<button
				type="button"
				aria-label={$i18n.t('echo.shell.common.dismiss')}
				onclick={() => inboxOpen.set(false)}
				class="rounded-md p-1 text-gray-500 hover:bg-gray-100 dark:hover:bg-gray-800"
			>
				<Icon name="x" className="size-4" />
			</button>
		</div>
	</div>

	<div class="min-h-0 flex-1 overflow-y-auto p-2">
		{#if $inboxItems.length === 0 && !$inboxLoading}
			<p class="px-2 py-8 text-center text-xs text-gray-500">
				{$i18n.t('echo.shell.inbox.empty')}
			</p>
		{:else}
			<ul class="flex flex-col gap-1.5">
				{#each $inboxItems as item (item.id)}
					<li
						class="group flex items-start gap-2 rounded-xl border p-2.5 text-xs transition {item.read
							? 'border-gray-200/70 bg-white dark:border-gray-800 dark:bg-gray-900/60'
							: 'border-sky-500/30 bg-sky-500/5 dark:border-sky-500/30'}"
					>
						<button
							type="button"
							onclick={() => void openNotification(item)}
							class="min-w-0 flex-1 text-left"
						>
							<div class="flex items-center justify-between gap-2">
								<span class="truncate font-semibold text-gray-900 dark:text-gray-100">
									{item.title || item.type}
								</span>
								<span class="shrink-0 text-[0.65rem] text-gray-400">
									{formatTime(item.created_at_ns)}
								</span>
							</div>
							{#if item.body}
								<p class="mt-0.5 line-clamp-2 text-[0.72rem] text-gray-600 dark:text-gray-400">
									{item.body}
								</p>
							{/if}
						</button>
						<button
							type="button"
							aria-label={$i18n.t('echo.shell.inbox.remove')}
							onclick={() => void removeInboxItem(getToken(), item.id)}
							class="rounded p-1 text-gray-400 opacity-0 hover:bg-gray-100 hover:text-red-600 group-hover:opacity-100 dark:hover:bg-gray-800"
						>
							<Icon name="trash" className="size-3.5" />
						</button>
					</li>
				{/each}
			</ul>
		{/if}

		{#if $inboxNextCursor}
			<div class="mt-2 flex justify-center">
				<button
					type="button"
					disabled={$inboxLoading}
					onclick={() => void loadMoreInbox(getToken())}
					class="rounded-lg border border-gray-200 px-3 py-1.5 text-xs hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:hover:bg-gray-800"
				>
					{$i18n.t('echo.shell.inbox.load_more')}
				</button>
			</div>
		{/if}
	</div>
</div>
