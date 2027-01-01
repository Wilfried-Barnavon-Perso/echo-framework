<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { toast } from 'svelte-sonner';
	import i18n from '$lib/i18n';
	import {
		deleteSharedChatById,
		getChatById,
		getChatShareById,
		shareChatById
	} from '$lib/apis/chats';
	import { copyToClipboard } from '$lib/utils';
	import Loader from '$lib/components/common/Loader.svelte';
	import Icon from '$lib/components/icons/Icon.svelte';

	let {
		chatId,
		show = $bindable(false)
	}: {
		chatId: string;
		show?: boolean;
	} = $props();

	let loading = $state(false);
	let busy = $state(false);
	let shareId = $state<string | null>(null);
	let shareMode = $state<'continue' | null>(null);

	let shareUrl = $derived(
		shareId && typeof window !== 'undefined' ? `${window.location.origin}/s/${shareId}` : ''
	);

	function getToken(): string {
		return typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
	}

	async function loadState() {
		if (!chatId) return;
		loading = true;
		try {
			const [chatData, shareData] = await Promise.all([
				getChatById(getToken(), chatId).catch(() => null),
				getChatShareById(getToken(), chatId).catch(() => null)
			]);
			const resolvedShareId =
				shareData?.id ??
				(typeof chatData?.share_id === 'string' && chatData.share_id ? chatData.share_id : null);
			shareId = resolvedShareId;
			shareMode = shareData?.share_mode === 'continue' ? 'continue' : null;
		} finally {
			loading = false;
		}
	}

	$effect(() => {
		if (show && chatId) {
			void loadState();
		}
	});

	async function createOrUpdateShare() {
		if (!chatId || busy) return;
		busy = true;
		try {
			const res = await shareChatById(getToken(), chatId, shareMode);
			const nextId = (res as Record<string, any>)?.share_id ?? res?.id ?? null;
			shareId = nextId ? String(nextId) : shareId;
			if (shareUrl) {
				await copyToClipboard(shareUrl);
				toast.success($i18n.t('echo.share.copied', { defaultValue: 'Share link copied.' }));
			}
		} catch (err) {
			toast.error(err instanceof Error ? err.message : String(err));
		} finally {
			busy = false;
		}
	}

	async function removeShare() {
		if (!chatId || busy) return;
		busy = true;
		try {
			await deleteSharedChatById(getToken(), chatId);
			shareId = null;
			shareMode = null;
			toast.success($i18n.t('echo.share.deleted', { defaultValue: 'Share link deleted.' }));
		} catch (err) {
			toast.error(err instanceof Error ? err.message : String(err));
		} finally {
			busy = false;
		}
	}

	async function copyLink() {
		if (!shareUrl) return;
		const ok = await copyToClipboard(shareUrl);
		if (ok) toast.success($i18n.t('echo.share.copied', { defaultValue: 'Share link copied.' }));
	}
</script>

{#if show}
	<!-- svelte-ignore a11y_no_static_element_interactions -->
	<div
		class="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
		onmousedown={() => (show = false)}
	>
		<div
			role="dialog"
			aria-modal="true"
			tabindex="-1"
			aria-label={$i18n.t('echo.share.title', { defaultValue: 'Share chat' })}
			class="w-full max-w-md rounded-2xl border border-gray-200 bg-white p-5 shadow-xl dark:border-gray-800 dark:bg-gray-900"
			onmousedown={(e) => e.stopPropagation()}
		>
			<div class="mb-3 flex items-center justify-between">
				<h2 class="text-sm font-medium text-gray-900 dark:text-gray-100">
					{$i18n.t('echo.share.title', { defaultValue: 'Share chat' })}
				</h2>
				<button
					type="button"
					aria-label={$i18n.t('echo.common.close')}
					class="rounded p-1 text-gray-400 hover:text-gray-700 dark:hover:text-gray-200"
					onclick={() => (show = false)}
				>
					<Icon name="x" className="size-4" />
				</button>
			</div>

			{#if loading}
				<div class="flex justify-center py-6"><Loader size="md" /></div>
			{:else}
				<div class="space-y-3 text-sm">
					<label class="flex items-center gap-2 text-xs text-gray-700 dark:text-gray-300">
						<input
		id="echo-lib-components-chat-sharechatmodal-1"
		name="echo-lib-components-chat-sharechatmodal-1"
							type="checkbox"
							checked={shareMode === 'continue'}
							onchange={(e) =>
								(shareMode = (e.currentTarget as HTMLInputElement).checked ? 'continue' : null)}
						/>
						<span>
							{$i18n.t('echo.share.allow_continue', {
								defaultValue: 'Allow recipients to continue this chat'
							})}
						</span>
					</label>

					{#if shareUrl}
						<div class="flex items-center gap-2 rounded-lg border border-gray-200 bg-gray-50 px-2.5 py-2 dark:border-gray-700 dark:bg-gray-850">
							<span class="min-w-0 flex-1 truncate text-xs text-gray-700 dark:text-gray-200">
								{shareUrl}
							</span>
							<button
								type="button"
								class="shrink-0 rounded p-1 text-gray-500 hover:bg-gray-200 dark:hover:bg-gray-700"
								aria-label={$i18n.t('echo.share.copy', { defaultValue: 'Copy link' })}
								onclick={copyLink}
							>
								<Icon name="copy" className="size-3.5" />
							</button>
						</div>
					{/if}

					<div class="flex items-center justify-between gap-2 pt-2">
						{#if shareId}
							<button
								type="button"
								disabled={busy}
								class="h-8 rounded-lg px-3 text-xs text-red-600 hover:bg-red-50 disabled:opacity-50 dark:text-red-400 dark:hover:bg-red-950/40"
								onclick={removeShare}
							>
								{$i18n.t('echo.share.delete', { defaultValue: 'Delete link' })}
							</button>
						{:else}
							<span></span>
						{/if}

						<button
							type="button"
							disabled={busy}
							class="inline-flex h-8 items-center gap-1.5 rounded-lg bg-gray-900 px-3.5 text-xs text-white hover:bg-black disabled:opacity-50 dark:bg-gray-100 dark:text-gray-900"
							onclick={createOrUpdateShare}
						>
							<Icon name="link" className="size-3.5" />
							<span>
								{shareId
									? $i18n.t('echo.share.update', { defaultValue: 'Update & copy' })
									: $i18n.t('echo.share.create', { defaultValue: 'Create link' })}
							</span>
						</button>
					</div>
				</div>
			{/if}
		</div>
	</div>
{/if}
