<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { updateUserStatus } from '$lib/apis/users';
	import { user } from '$lib/stores';
	import Emoji from '$lib/components/common/Emoji.svelte';
	import EmojiPicker from '$lib/components/common/EmojiPicker.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		show = $bindable(false),
		onSave
	}: {
		show?: boolean;
		onSave?: () => void | Promise<void>;
	} = $props();

	let statusEmoji = $state('');
	let statusMessage = $state('');
	let pickerOpen = $state(false);
	let saving = $state(false);
	let errorMsg = $state('');

	$effect(() => {
		if (show) {
			statusEmoji = typeof $user?.status_emoji === 'string' ? $user.status_emoji : '';
			statusMessage = typeof $user?.status_message === 'string' ? $user.status_message : '';
			pickerOpen = false;
			errorMsg = '';
		}
	});

	const submit = async () => {
		saving = true;
		errorMsg = '';
		try {
			const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
			await updateUserStatus(token, {
				status_emoji: statusEmoji,
				status_message: statusMessage.trim()
			});
			await onSave?.();
			show = false;
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.shell.errors.generic');
		} finally {
			saving = false;
		}
	};
</script>

{#if show}
	<div class="fixed inset-0 z-[150] flex items-center justify-center bg-black/50 p-4">
		<div
			role="dialog"
			aria-modal="true"
			class="w-full max-w-sm rounded-2xl border border-gray-200 bg-white p-4 shadow-xl dark:border-gray-800 dark:bg-gray-900"
		>
			<div class="mb-3 flex items-center justify-between">
				<h2 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
					{$i18n.t('echo.shell.user_menu.status_title')}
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

			<div class="relative mb-3 flex items-center gap-2">
				<button
					type="button"
					onclick={() => (pickerOpen = !pickerOpen)}
					class="flex size-9 shrink-0 items-center justify-center rounded-lg border border-gray-200 bg-gray-50 text-base hover:bg-gray-100 dark:border-gray-700 dark:bg-gray-800"
				>
					{#if statusEmoji}
						<Emoji shortCode={statusEmoji} className="size-5" />
					{:else}
						<Icon name="sparkles" className="size-4 text-gray-400" />
					{/if}
				</button>
				<input
		id="echo-lib-components-layout-sidebar-userstatusmodal-1"
		name="echo-lib-components-layout-sidebar-userstatusmodal-1"
					type="text"
					bind:value={statusMessage}
					placeholder={$i18n.t('echo.shell.user_menu.status_placeholder')}
					class="min-w-0 flex-1 rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none focus:border-gray-400 dark:border-gray-700 dark:bg-gray-950"
				/>
				{#if pickerOpen}
					<div class="absolute left-0 top-full z-50 mt-1">
						<EmojiPicker
							searchPlaceholder={$i18n.t('echo.shell.sidebar.search_placeholder')}
							onSelect={(code) => {
								statusEmoji = code;
								pickerOpen = false;
							}}
						/>
					</div>
				{/if}
			</div>

			{#if errorMsg}
				<p class="mb-2 text-xs text-red-600 dark:text-red-400">{errorMsg}</p>
			{/if}

			<div class="flex justify-end gap-2">
				<button
					type="button"
					onclick={() => (show = false)}
					class="rounded-lg border border-gray-200 px-3 py-1.5 text-xs font-medium hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
				>
					{$i18n.t('echo.shell.common.cancel')}
				</button>
				<button
					type="button"
					disabled={saving}
					onclick={() => void submit()}
					class="rounded-lg bg-gray-900 px-3 py-1.5 text-xs font-medium text-white hover:bg-gray-800 disabled:opacity-50 dark:bg-white dark:text-gray-900"
				>
					{$i18n.t('echo.shell.folders.save')}
				</button>
			</div>
		</div>
	</div>
{/if}
