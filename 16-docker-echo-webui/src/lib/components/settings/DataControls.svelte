<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import { archiveAllChats, getAllChats, importChats } from '$lib/apis/chats';
	import { deleteAllMyChats } from '$lib/apis/admin';
	import { refreshChatList } from '$lib/stores/chatList';
	import ConfirmDialog from '$lib/components/chat/ConfirmDialog.svelte';
	import SharedChatsModal from '$lib/components/layout/Modals/SharedChatsModal.svelte';
	import FilesModal from '$lib/components/layout/Modals/FilesModal.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let showShared = $state(false);
	let showFiles = $state(false);
	let showArchiveConfirm = $state(false);
	let showDeleteConfirm = $state(false);
	let busy = $state(false);
	let importInputEl = $state<HTMLInputElement | null>(null);

	const getToken = () =>
		typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';

	async function exportJson() {
		busy = true;
		try {
			const data = await getAllChats(getToken());
			const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
			const url = URL.createObjectURL(blob);
			const link = document.createElement('a');
			link.href = url;
			link.download = `echo-chats-${Date.now()}.json`;
			document.body.appendChild(link);
			link.click();
			link.remove();
			URL.revokeObjectURL(url);
			toast.success($i18n.t('echo.settings.export_ok', { defaultValue: 'Export JSON terminé.' }));
		} catch {
			toast.error($i18n.t('echo.settings.export_error', { defaultValue: 'Échec de l’export JSON.' }));
		} finally {
			busy = false;
		}
	}

	async function handleImport(event: Event) {
		const input = event.currentTarget as HTMLInputElement;
		const file = input.files?.[0];
		input.value = '';
		if (!file) return;
		busy = true;
		try {
			const text = await file.text();
			const parsed = JSON.parse(text);
			const list = Array.isArray(parsed) ? parsed : [parsed];
			await importChats(getToken(), list);
			await refreshChatList(getToken(), { refreshPinned: true });
			toast.success($i18n.t('echo.settings.import_ok', { defaultValue: 'Import JSON terminé.' }));
		} catch {
			toast.error($i18n.t('echo.settings.import_error', { defaultValue: 'Fichier JSON invalide.' }));
		} finally {
			busy = false;
		}
	}

	async function doArchiveAll() {
		busy = true;
		try {
			await archiveAllChats(getToken());
			await refreshChatList(getToken(), { refreshPinned: true });
			toast.success($i18n.t('echo.settings.archived_all_ok', { defaultValue: 'Toutes les conversations ont été archivées.' }));
		} catch {
			toast.error($i18n.t('echo.settings.archived_all_error', { defaultValue: 'Impossible d’archiver les conversations.' }));
		} finally {
			busy = false;
		}
	}

	async function doDeleteAll() {
		busy = true;
		try {
			await deleteAllMyChats(getToken());
			await refreshChatList(getToken(), { refreshPinned: true });
			toast.success($i18n.t('echo.settings.deleted_all_ok', { defaultValue: 'Toutes les conversations ont été supprimées.' }));
		} catch {
			toast.error($i18n.t('echo.settings.deleted_all_error', { defaultValue: 'Impossible de supprimer les conversations.' }));
		} finally {
			busy = false;
		}
	}
</script>

<div class="space-y-4 text-xs text-gray-800 dark:text-gray-200">
	<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
		{$i18n.t('echo.settings.tab_data_controls', { defaultValue: 'Contrôles des données' })}
	</h3>

	<div class="divide-y divide-gray-200/70 rounded-xl border border-gray-200/80 dark:divide-gray-800 dark:border-gray-800">
		<div class="flex items-center justify-between gap-3 p-3">
			<span>{$i18n.t('echo.settings.shared_links', { defaultValue: 'Conversations partagées' })}</span>
			<button
				type="button"
				onclick={() => (showShared = true)}
				class="rounded-lg border border-gray-200 px-3 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				{$i18n.t('echo.shell.common.open', { defaultValue: 'Ouvrir' })}
			</button>
		</div>

		<div class="flex items-center justify-between gap-3 p-3">
			<span>{$i18n.t('echo.settings.stored_files', { defaultValue: 'Fichiers téléversés' })}</span>
			<button
				type="button"
				onclick={() => (showFiles = true)}
				class="rounded-lg border border-gray-200 px-3 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				{$i18n.t('echo.shell.common.open', { defaultValue: 'Ouvrir' })}
			</button>
		</div>

		<div class="flex items-center justify-between gap-3 p-3">
			<div>
				<div>{$i18n.t('echo.settings.archived_chats', { defaultValue: 'Conversations archivées' })}</div>
				<div class="text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.settings.archived_chats_desc', { defaultValue: 'Gérer les discussions archivées dans l’espace de travail.' })}
				</div>
			</div>
			<a
				href="/workspace/archived"
				class="rounded-lg border border-gray-200 px-3 py-1 hover:bg-gray-50 dark:border-gray-700 dark:hover:bg-gray-800"
			>
				{$i18n.t('echo.shell.common.open', { defaultValue: 'Ouvrir' })}
			</a>
		</div>

		<div class="flex items-center justify-between gap-3 p-3">
			<span>{$i18n.t('echo.settings.import_export_json', { defaultValue: 'Import / Export JSON' })}</span>
			<div class="flex items-center gap-2">
				<input
					bind:this={importInputEl}
					id="settings-data-import-json"
					name="importChatsJson"
					type="file"
					accept="application/json,.json"
					onchange={(e) => void handleImport(e)}
					class="sr-only"
				/>
				<button
					type="button"
					disabled={busy}
					onclick={() => importInputEl?.click()}
					class="rounded-lg border border-gray-200 px-3 py-1 hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:hover:bg-gray-800"
				>
					{$i18n.t('echo.settings.import_btn', { defaultValue: 'Importer' })}
				</button>
				<button
					type="button"
					disabled={busy}
					onclick={() => void exportJson()}
					class="rounded-lg border border-gray-200 px-3 py-1 hover:bg-gray-50 disabled:opacity-50 dark:border-gray-700 dark:hover:bg-gray-800"
				>
					{$i18n.t('echo.settings.export_btn', { defaultValue: 'Exporter' })}
				</button>
			</div>
		</div>

		<div class="flex items-center justify-between gap-3 p-3">
			<span>{$i18n.t('echo.settings.archive_all', { defaultValue: 'Archiver toutes les conversations' })}</span>
			<button
				type="button"
				disabled={busy}
				onclick={() => (showArchiveConfirm = true)}
				class="rounded-lg border border-amber-300 px-3 py-1 text-amber-800 hover:bg-amber-50 disabled:opacity-50 dark:border-amber-800 dark:text-amber-300 dark:hover:bg-amber-950/40"
			>
				{$i18n.t('echo.settings.archive_all_btn', { defaultValue: 'Tout archiver' })}
			</button>
		</div>

		<div class="flex items-center justify-between gap-3 p-3">
			<span class="text-red-700 dark:text-red-400">
				{$i18n.t('echo.settings.delete_all', { defaultValue: 'Supprimer toutes les conversations' })}
			</span>
			<button
				type="button"
				disabled={busy}
				onclick={() => (showDeleteConfirm = true)}
				class="rounded-lg bg-red-600 px-3 py-1 text-white hover:bg-red-700 disabled:opacity-50"
			>
				{$i18n.t('echo.settings.delete_all_btn', { defaultValue: 'Tout supprimer' })}
			</button>
		</div>
	</div>
</div>

<SharedChatsModal bind:show={showShared} />
<FilesModal bind:show={showFiles} />

<ConfirmDialog
	bind:show={showArchiveConfirm}
	title={$i18n.t('echo.settings.archive_all', { defaultValue: 'Archiver toutes les conversations' })}
	message={$i18n.t('echo.settings.archive_all_confirm', { defaultValue: 'Confirmer l’archivage de l’ensemble de vos conversations ?' })}
	onConfirm={() => void doArchiveAll()}
/>

<ConfirmDialog
	bind:show={showDeleteConfirm}
	title={$i18n.t('echo.settings.delete_all', { defaultValue: 'Supprimer toutes les conversations' })}
	message={$i18n.t('echo.settings.delete_all_confirm', { defaultValue: 'Cette action est irréversible. Supprimer toutes vos conversations ?' })}
	onConfirm={() => void doDeleteAll()}
/>
