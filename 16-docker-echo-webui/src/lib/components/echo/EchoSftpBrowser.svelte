<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';
	import EchoSpinner from '$lib/components/echo/ui/EchoSpinner.svelte';
	import {
		deleteEchoSftp,
		downloadEchoSftpToCodex,
		getEchoCodexTree,
		getEchoToken,
		listEchoSftp,
		mkdirEchoSftp,
		renameEchoSftp,
		resetEchoChatRemotePermissions,
		updateEchoChatRemotePermissions,
		uploadEchoSftpFromCodex,
		type EchoRemotePermissions,
		type EchoSftpEntry
	} from '$lib/apis/echo';
	import {
		DEFAULT_ECHO_REMOTE_PERMISSIONS,
		echoChatRemotePermissions,
		refreshEchoChatRemotePermissions
	} from '$lib/stores/echo';

	export let chatId = '';
	export let accountId = '';
	export let targetLabel = '';
	export let mode: 'drawer' | 'tab' = 'drawer';
	export let embedded = false;
	export let onClose: (() => void) | null = null;

	const i18n: Writable<i18nType> = getContext('i18n');

	let currentPath = '.';
	let resolvedTarget = '';
	let entries: EchoSftpEntry[] = [];
	let truncated = false;
	let totalEntries = 0;
	let loading = false;
	let errorMsg = '';
	let mutating = false;
	let lastLoadKey = '';
	let listSeq = 0;

	// Permissions popover (mode === 'tab')
	let permsMenuOpen = false;
	let permsMenuWrapper: HTMLDivElement | null = null;
	let permsToggling = false;

	// Inline mkdir
	let mkdirOpen = false;
	let newFolderName = '';

	// Inline import (SFTP -> Codex)
	let importEntry: EchoSftpEntry | null = null;
	let importTargetIsDir = false;
	let importWorkspace: 'main' | 'sandbox' = 'sandbox';
	let importLocalPath = '';
	let importOverwrite = false;

	// Inline rename & delete confirm
	let renamingPath = '';
	let renameValue = '';
	let confirmDeletePath = '';

	// Inline upload (Codex -> SFTP)
	let uploadOpen = false;
	let uploadWorkspace: 'main' | 'sandbox' = 'sandbox';
	let uploadDir = '';
	let uploadTreeEntries: any[] = [];
	let uploadTreeLoading = false;
	let uploadSelectedLocalPath = '';
	let uploadSelectedIsDir = false;
	let uploadRemotePath = '';
	let uploadOverwrite = false;

	// Inline remote path import (SFTP -> Codex)
	let remoteImportOpen = false;
	let remoteImportPath = '';
	let remoteImportWorkspace: 'sandbox' | 'main' = 'sandbox';
	let remoteImportLocalPath = '';
	let remoteImportOverwrite = false;
	let remoteImportRecursive = false;

	const REMOTE_PERM_ITEMS: Array<{
		key: keyof EchoRemotePermissions;
		labelKey: string;
		descKey: string;
	}> = [
		{
			key: 'ssh_read',
			labelKey: 'echo.remote_perms.ssh_read',
			descKey: 'echo.remote_perms.ssh_read_desc'
		},
		{
			key: 'ssh_exec',
			labelKey: 'echo.remote_perms.ssh_exec',
			descKey: 'echo.remote_perms.ssh_exec_desc'
		},
		{
			key: 'sftp_ro',
			labelKey: 'echo.remote_perms.sftp_ro',
			descKey: 'echo.remote_perms.sftp_ro_desc'
		},
		{
			key: 'sftp_rw',
			labelKey: 'echo.remote_perms.sftp_rw',
			descKey: 'echo.remote_perms.sftp_rw_desc'
		}
	];

	$: permsState = chatId ? $echoChatRemotePermissions[chatId] : undefined;
	$: effectivePerms = permsState?.permissions ?? DEFAULT_ECHO_REMOTE_PERMISSIONS;
	$: permsOverridden = Boolean(permsState?.overridden);
	$: sshPermSummary = effectivePerms.ssh_exec
		? 'R/X'
		: effectivePerms.ssh_read
			? 'R'
			: '—';
	$: sftpPermSummary = effectivePerms.sftp_rw
		? 'RW'
		: effectivePerms.sftp_ro
			? 'RO'
			: '—';

	$: loadKey = chatId && accountId ? `${chatId}:${accountId}` : '';
	$: if (loadKey && loadKey !== lastLoadKey) {
		lastLoadKey = loadKey;
		currentPath = '.';
		importEntry = null;
		renamingPath = '';
		confirmDeletePath = '';
		mkdirOpen = false;
		uploadOpen = false;
		remoteImportOpen = false;
		void loadDirectory('.');
		void refreshEchoChatRemotePermissions(chatId);
	}

	const isWindowsDrivePath = (p: string): boolean =>
		/^\/?[A-Za-z]:(?:\/|$)/.test((p || '').trim());

	const isWindowsDriveRoot = (p: string): boolean =>
		/^\/?[A-Za-z]:\/?$/.test((p || '').trim());

	const joinRemotePath = (baseDir: string, name: string): string => {
		const cleanName = name.trim().replace(/^\/+/, '');
		if (!cleanName) return baseDir || '.';
		if (name.trim().startsWith('/') || isWindowsDrivePath(name.trim())) return name.trim();
		if (!baseDir || baseDir === '.') return cleanName;
		if (baseDir === '/') return `/${cleanName}`;
		return `${baseDir.replace(/\/+$/, '')}/${cleanName}`;
	};

	const getParentRemotePath = (path: string): string => {
		const clean = (path || '.').trim();
		if (isWindowsDrivePath(clean)) {
			const driveMatch = clean.match(/^\/?([A-Za-z]:)(.*)$/);
			if (driveMatch) {
				const driveRoot = `/${driveMatch[1]}`;
				const rest = (driveMatch[2] || '').replace(/\/+$/, '');
				if (!rest) return driveRoot;
				const idx = rest.lastIndexOf('/');
				return idx <= 0 ? driveRoot : `${driveRoot}${rest.slice(0, idx)}`;
			}
		}
		if (clean === '/') return '/';
		if (clean === '.' || !clean) return '..';
		if (clean.startsWith('/')) {
			const trimmed = clean.replace(/\/+$/, '');
			const idx = trimmed.lastIndexOf('/');
			return idx <= 0 ? '/' : trimmed.slice(0, idx);
		}
		if (clean === '..' || clean.endsWith('/..')) return `${clean}/..`;
		const idx = clean.lastIndexOf('/');
		return idx <= 0 ? '.' : clean.slice(0, idx);
	};

	const getDirFromEntryPath = (fullPath: string): string => {
		const clean = (fullPath || '').replace(/\/+$/, '');
		const idx = clean.lastIndexOf('/');
		if (idx < 0) return '.';
		if (idx === 0) return '/';
		return clean.slice(0, idx);
	};

	$: breadcrumbs = (() => {
		const raw = (currentPath || '.').trim();
		if (isWindowsDrivePath(raw)) {
			const hasLeadingSlash = raw.startsWith('/');
			const parts = raw.replace(/^\/+/, '').split('/').filter(Boolean);
			if (parts.length === 0) return [{ label: '/', path: '/' }];
			const drive = parts[0];
			const rootPath = hasLeadingSlash ? `/${drive}` : `${drive}/`;
			const crumbs = [{ label: drive, path: rootPath }];
			let acc = hasLeadingSlash ? `/${drive}` : drive;
			for (const part of parts.slice(1)) {
				acc = `${acc}/${part}`;
				crumbs.push({ label: part, path: acc });
			}
			return crumbs;
		}
		if (raw === '/' || raw.startsWith('/')) {
			const parts = raw.split('/').filter(Boolean);
			const crumbs = [{ label: '/', path: '/' }];
			let acc = '';
			for (const part of parts) {
				acc = `${acc}/${part}`;
				crumbs.push({ label: part, path: acc });
			}
			return crumbs;
		}
		const cleanRel = raw.replace(/^\.\//, '');
		const crumbs = [{ label: '~', path: '.' }];
		if (!cleanRel || cleanRel === '.') return crumbs;
		let acc = '';
		for (const part of cleanRel.split('/').filter(Boolean)) {
			acc = acc ? `${acc}/${part}` : part;
			crumbs.push({ label: part, path: acc });
		}
		return crumbs;
	})();

	$: sortedEntries = [...entries].sort((a, b) => {
		if (a.is_dir !== b.is_dir) return a.is_dir ? -1 : 1;
		return a.name.localeCompare(b.name);
	});
	$: dirCount = sortedEntries.filter((entry) => entry.is_dir).length;
	$: fileCount = sortedEntries.length - dirCount;

	const formatBytes = (bytes: number): string => {
		if (!Number.isFinite(bytes) || bytes < 0) return '0 B';
		if (bytes < 1024) return `${bytes} B`;
		const units = ['KB', 'MB', 'GB', 'TB'];
		let value = bytes / 1024;
		let idx = 0;
		while (value >= 1024 && idx < units.length - 1) {
			value /= 1024;
			idx++;
		}
		return `${value >= 10 ? value.toFixed(0) : value.toFixed(1)} ${units[idx]}`;
	};

	const loadDirectory = async (remotePath = currentPath) => {
		const token = getEchoToken();
		if (!token || !chatId || !accountId) {
			errorMsg = $i18n.t('echo.sftp.no_account_error');
			return;
		}
		const seq = ++listSeq;
		loading = true;
		errorMsg = '';
		try {
			const res = await listEchoSftp(token, chatId, accountId, remotePath);
			if (seq !== listSeq) return;
			currentPath = res?.path || remotePath || '.';
			resolvedTarget = res?.target || targetLabel;
			entries = Array.isArray(res?.entries) ? res.entries : [];
			truncated = Boolean(res?.truncated);
			totalEntries = typeof res?.total === 'number' ? res.total : entries.length;
		} catch (e: any) {
			if (seq !== listSeq) return;
			errorMsg = e?.message || $i18n.t('echo.api.sftp_error');
		} finally {
			if (seq === listSeq) {
				loading = false;
			}
		}
	};

	const handleToggleRemotePerm = async (key: keyof EchoRemotePermissions) => {
		if (permsToggling || !chatId) return;
		const token = getEchoToken();
		if (!token) return;
		permsToggling = true;
		try {
			const next = await updateEchoChatRemotePermissions(token, chatId, {
				[key]: !effectivePerms[key]
			});
			echoChatRemotePermissions.update((all) => ({ ...all, [chatId]: next }));
		} catch (e: any) {
			toast.error(e?.message || $i18n.t('echo.api.remote_permissions_error'));
		} finally {
			permsToggling = false;
		}
	};

	const handleResetRemotePermissions = async () => {
		if (permsToggling || !chatId || !permsOverridden) return;
		const token = getEchoToken();
		if (!token) return;
		permsToggling = true;
		try {
			const next = await resetEchoChatRemotePermissions(token, chatId);
			echoChatRemotePermissions.update((all) => ({ ...all, [chatId]: next }));
		} catch (e: any) {
			toast.error(e?.message || $i18n.t('echo.api.remote_permissions_error'));
		} finally {
			permsToggling = false;
		}
	};

	const handleWindowClick = (event: MouseEvent) => {
		if (!permsMenuOpen || !permsMenuWrapper) return;
		const target = event.target as Node | null;
		if (target && !permsMenuWrapper.contains(target)) {
			permsMenuOpen = false;
		}
	};

	const handleWindowKeydown = (event: KeyboardEvent) => {
		if (permsMenuOpen && event.key === 'Escape') {
			permsMenuOpen = false;
		}
	};

	const handleCreateFolder = async () => {
		const cleanName = newFolderName.trim();
		if (!cleanName || mutating) return;
		const token = getEchoToken();
		if (!token) return;
		const remotePath = joinRemotePath(currentPath, cleanName);
		mutating = true;
		try {
			await mkdirEchoSftp(token, chatId, {
				account_id: accountId,
				remote_path: remotePath,
				parents: true
			});
			toast.success($i18n.t('echo.sftp.mkdir_success', { path: remotePath }));
			mkdirOpen = false;
			newFolderName = '';
			await loadDirectory(currentPath);
		} catch (e: any) {
			toast.error(e?.message || $i18n.t('echo.api.sftp_error'));
		} finally {
			mutating = false;
		}
	};

	const openImportForm = (entry: EchoSftpEntry) => {
		importEntry = entry;
		importTargetIsDir = Boolean(entry.is_dir);
		importLocalPath = entry.name;
		importOverwrite = false;
		renamingPath = '';
		confirmDeletePath = '';
	};

	const handleConfirmImport = async () => {
		if (!importEntry || mutating) return;
		const token = getEchoToken();
		if (!token) return;
		const localTarget = importLocalPath.trim() || importEntry.name;
		mutating = true;
		try {
			const res = await downloadEchoSftpToCodex(token, chatId, {
				account_id: accountId,
				remote_path: importEntry.path,
				workspace: importWorkspace,
				local_path: localTarget,
				overwrite: importOverwrite,
				recursive: importTargetIsDir
			});
			const savedPath = res?.local_path || localTarget;
			if (res?.is_dir) {
				toast.success(
					$i18n.t('echo.sftp.import_dir_success', {
						path: savedPath,
						count: res.files_count ?? 0
					})
				);
			} else {
				toast.success($i18n.t('echo.sftp.import_success', { path: savedPath }));
			}
			importEntry = null;
			importTargetIsDir = false;
		} catch (e: any) {
			toast.error(e?.message || $i18n.t('echo.api.sftp_error'));
		} finally {
			mutating = false;
		}
	};

	const startRename = (entry: EchoSftpEntry) => {
		renamingPath = entry.path;
		renameValue = entry.name;
		importEntry = null;
		confirmDeletePath = '';
	};

	const handleConfirmRename = async (entry: EchoSftpEntry) => {
		const clean = renameValue.trim();
		if (!clean || clean === entry.name || mutating) {
			renamingPath = '';
			return;
		}
		const token = getEchoToken();
		if (!token) return;
		const newPath = clean.startsWith('/')
			? clean
			: joinRemotePath(getDirFromEntryPath(entry.path), clean);
		mutating = true;
		try {
			await renameEchoSftp(token, chatId, {
				account_id: accountId,
				old_path: entry.path,
				new_path: newPath
			});
			toast.success($i18n.t('echo.sftp.rename_success', { name: clean }));
			renamingPath = '';
			await loadDirectory(currentPath);
		} catch (e: any) {
			toast.error(e?.message || $i18n.t('echo.api.sftp_error'));
		} finally {
			mutating = false;
		}
	};

	const handleConfirmDelete = async (entry: EchoSftpEntry) => {
		if (mutating) return;
		const token = getEchoToken();
		if (!token) return;
		mutating = true;
		try {
			await deleteEchoSftp(token, chatId, {
				account_id: accountId,
				remote_path: entry.path,
				recursive: entry.is_dir
			});
			toast.success($i18n.t('echo.sftp.delete_success', { name: entry.name }));
			confirmDeletePath = '';
			await loadDirectory(currentPath);
		} catch (e: any) {
			toast.error(e?.message || $i18n.t('echo.api.sftp_error'));
		} finally {
			mutating = false;
		}
	};

	const getCodexEntryPath = (entry: any): string =>
		typeof entry === 'string'
			? entry.replace(/^\/+/, '')
			: String(entry?.path || entry?.filename || entry?.name || '').replace(/^\/+/, '');

	const getCodexEntryName = (entry: any): string => {
		if (typeof entry === 'string') return entry.split('/').pop() || entry;
		const p = getCodexEntryPath(entry);
		return String(entry?.name || (p ? p.split('/').pop() : '') || '');
	};

	const isCodexDirEntry = (entry: any): boolean =>
		typeof entry === 'object' &&
		entry !== null &&
		(Boolean(entry?.is_dir) ||
			['directory', 'dir', 'folder'].includes(String(entry?.type || '').toLowerCase()));

	const loadCodexTree = async (ws = uploadWorkspace, dir = uploadDir) => {
		const token = getEchoToken();
		if (!token || !chatId) return;
		uploadTreeLoading = true;
		try {
			const res = await getEchoCodexTree(token, chatId, ws, dir);
			const raw = res?.entries || res || [];
			uploadTreeEntries = Array.isArray(raw) ? raw : [];
		} catch (e: any) {
			uploadTreeEntries = [];
			toast.error(e?.message || $i18n.t('echo.api.sftp_error'));
		} finally {
			uploadTreeLoading = false;
		}
	};

	const toggleUploadPanel = () => {
		uploadOpen = !uploadOpen;
		if (uploadOpen) {
			mkdirOpen = false;
			remoteImportOpen = false;
			uploadDir = '';
			uploadSelectedLocalPath = '';
			uploadSelectedIsDir = false;
			uploadRemotePath = '';
			void loadCodexTree(uploadWorkspace, '');
		}
	};

	const toggleRemoteImportPanel = () => {
		remoteImportOpen = !remoteImportOpen;
		if (remoteImportOpen) {
			mkdirOpen = false;
			uploadOpen = false;
			remoteImportPath =
				currentPath === '/' ? '/' : `${currentPath.replace(/\/+$/, '')}/`;
			remoteImportLocalPath = '';
			remoteImportOverwrite = false;
			remoteImportRecursive = false;
		}
	};

	const handleRemoteImportToCodex = async () => {
		const cleanRemote = remoteImportPath.trim();
		if (!cleanRemote || mutating) return;
		const token = getEchoToken();
		if (!token) return;
		const baseName = cleanRemote.replace(/\/+$/, '').split('/').pop() || 'file';
		const localTarget = remoteImportLocalPath.trim() || baseName;
		mutating = true;
		try {
			const res = await downloadEchoSftpToCodex(token, chatId, {
				account_id: accountId,
				remote_path: cleanRemote,
				workspace: remoteImportWorkspace,
				local_path: localTarget,
				overwrite: remoteImportOverwrite,
				recursive: remoteImportRecursive
			});
			const savedPath = res?.local_path || localTarget;
			if (res?.is_dir) {
				toast.success(
					$i18n.t('echo.sftp.import_dir_success', {
						path: savedPath,
						count: res.files_count ?? 0
					})
				);
			} else {
				toast.success($i18n.t('echo.sftp.import_success', { path: savedPath }));
			}
			remoteImportOpen = false;
			remoteImportLocalPath = '';
			remoteImportRecursive = false;
		} catch (e: any) {
			toast.error(e?.message || $i18n.t('echo.api.sftp_error'));
		} finally {
			mutating = false;
		}
	};

	const handleSelectCodexFile = (entry: any) => {
		const path = getCodexEntryPath(entry);
		const name = getCodexEntryName(entry);
		if (isCodexDirEntry(entry)) {
			uploadDir = path;
			void loadCodexTree(uploadWorkspace, path);
			return;
		}
		uploadSelectedLocalPath = path;
		uploadSelectedIsDir = false;
		uploadRemotePath = joinRemotePath(currentPath, name);
	};

	const handleSelectCodexDirForUpload = (entry: any) => {
		const path = getCodexEntryPath(entry);
		const name = getCodexEntryName(entry);
		uploadSelectedLocalPath = path;
		uploadSelectedIsDir = true;
		uploadRemotePath = joinRemotePath(currentPath, name);
	};

	const handleUploadFromCodex = async () => {
		if (!uploadSelectedLocalPath || mutating) return;
		const token = getEchoToken();
		if (!token) return;
		const targetRemote = uploadRemotePath.trim() || joinRemotePath(currentPath, uploadSelectedLocalPath.split('/').pop() || 'file');
		mutating = true;
		try {
			const res = await uploadEchoSftpFromCodex(token, chatId, {
				account_id: accountId,
				workspace: uploadWorkspace,
				local_path: uploadSelectedLocalPath,
				remote_path: targetRemote,
				overwrite: uploadOverwrite,
				recursive: uploadSelectedIsDir
			});
			if (res?.is_dir) {
				toast.success(
					$i18n.t('echo.sftp.upload_dir_success', {
						path: targetRemote,
						count: res.files_count ?? 0
					})
				);
			} else {
				toast.success($i18n.t('echo.sftp.upload_success', { path: targetRemote }));
			}
			uploadOpen = false;
			uploadSelectedLocalPath = '';
			uploadSelectedIsDir = false;
			uploadRemotePath = '';
			await loadDirectory(currentPath);
		} catch (e: any) {
			toast.error(e?.message || $i18n.t('echo.api.sftp_error'));
		} finally {
			mutating = false;
		}
	};
</script>

<svelte:window on:click={handleWindowClick} on:keydown={handleWindowKeydown} />

<!-- svelte-ignore a11y-no-static-element-interactions -->
<div
	class="flex h-full min-h-0 flex-col bg-white dark:bg-gray-900 text-xs select-none"
	on:dragover|stopPropagation
	on:drop|stopPropagation
>
	<!-- En-tête (masqué en mode embedded ou drawer) -->
	{#if !embedded && mode === 'tab'}
	<div
		class="h-8 shrink-0 px-2.5 border-b border-gray-200/80 dark:border-gray-800 bg-gray-50/80 dark:bg-gray-900/70 flex items-center justify-between gap-2"
	>
		<div class="min-w-0 flex items-center gap-1.5">
			<span
				class="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-semibold bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-500/25 shrink-0"
			>
				SFTP
			</span>
			<span class="font-semibold text-gray-800 dark:text-gray-200 truncate">
				{accountId}
			</span>
			{#if resolvedTarget || targetLabel}
				<span
					class="text-[11px] font-mono text-gray-500 dark:text-gray-400 truncate"
					title={resolvedTarget || targetLabel}
				>
					{resolvedTarget || targetLabel}
				</span>
			{/if}
		</div>

		<div class="shrink-0 flex items-center gap-1.5">
			{#if mode === 'tab'}
				<div class="relative inline-flex shrink-0" bind:this={permsMenuWrapper}>
					<button
						type="button"
						aria-expanded={permsMenuOpen}
						title={$i18n.t('echo.remote_perms.chat_title')}
						class="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] font-medium border transition {effectivePerms.ssh_exec ||
						effectivePerms.sftp_rw
							? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border-emerald-500/25 hover:bg-emerald-500/20'
							: 'bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/30 hover:bg-amber-500/25'}"
						on:click={() => {
							permsMenuOpen = !permsMenuOpen;
						}}
					>
						<span class="font-mono">SSH {sshPermSummary} · SFTP {sftpPermSummary}</span>
						{#if permsOverridden}
							<span class="text-amber-500 font-bold" aria-hidden="true">*</span>
						{/if}
					</button>

					{#if permsMenuOpen}
						<div
							class="absolute right-0 top-full mt-1 z-30 w-72 rounded-xl border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 shadow-lg p-3 space-y-2.5 text-xs"
						>
							<div
								class="flex items-center justify-between gap-2 pb-1.5 border-b border-gray-200/80 dark:border-gray-800"
							>
								<span class="font-semibold text-gray-900 dark:text-gray-100 truncate">
									{$i18n.t('echo.remote_perms.chat_title')}
								</span>
								<span
									class="px-1.5 py-0.5 rounded text-[10px] font-medium shrink-0 {permsOverridden
										? 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
										: 'bg-gray-100 dark:bg-gray-800 text-gray-500 dark:text-gray-400'}"
								>
									{permsOverridden
										? $i18n.t('echo.remote_perms.overridden_badge')
										: $i18n.t('echo.remote_perms.default_badge')}
								</span>
							</div>

							<div class="space-y-2">
								{#each REMOTE_PERM_ITEMS as item (item.key)}
									{@const enabled = effectivePerms[item.key]}
									<div class="flex items-center justify-between gap-2.5">
										<div class="min-w-0">
											<div class="font-medium text-gray-800 dark:text-gray-200 truncate">
												{$i18n.t(item.labelKey)}
											</div>
											<div class="text-[10px] text-gray-500 dark:text-gray-400 leading-tight">
												{$i18n.t(item.descKey)}
											</div>
										</div>

										<button
											type="button"
											role="switch"
											aria-checked={enabled}
											aria-label={$i18n.t(item.labelKey)}
											disabled={permsToggling || !chatId}
											class="relative inline-flex h-4 w-7 shrink-0 cursor-pointer items-center rounded-full border-2 border-transparent transition-colors duration-150 focus:outline-none disabled:opacity-45 disabled:cursor-not-allowed {enabled
												? 'bg-emerald-500'
												: 'bg-gray-300 dark:bg-gray-700'}"
											on:click={() => handleToggleRemotePerm(item.key)}
										>
											<span
												class="pointer-events-none inline-block h-3 w-3 transform rounded-full bg-white shadow transition duration-150 {enabled
													? 'translate-x-3'
													: 'translate-x-0'}"
											></span>
										</button>
									</div>
								{/each}
							</div>

							<div class="pt-1.5 border-t border-gray-200/80 dark:border-gray-800 flex justify-end">
								<button
									type="button"
									disabled={permsToggling || !permsOverridden || !chatId}
									class="px-2 py-1 rounded-md text-[11px] font-medium bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 transition disabled:opacity-45 disabled:cursor-not-allowed"
									on:click={handleResetRemotePermissions}
								>
									{$i18n.t('echo.remote_perms.reset_default')}
								</button>
							</div>
						</div>
					{/if}
				</div>
			{:else if onClose}
				<button
					type="button"
					class="p-1 rounded text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-100 hover:bg-gray-200/70 dark:hover:bg-gray-800 transition"
					aria-label={$i18n.t('echo.sftp.close')}
					title={$i18n.t('echo.sftp.close')}
					on:click={onClose}
				>
					<svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
						<path d="M18 6L6 18M6 6l12 12" />
					</svg>
				</button>
			{/if}
		</div>
	</div>
	{/if}

	<!-- Barre d'outils & fil d'Ariane -->
	<div class="shrink-0 px-2.5 py-1.5 border-b border-gray-200/70 dark:border-gray-800 space-y-1.5">
		<div class="flex items-center justify-between gap-1.5">
			<div class="flex items-center gap-1.5 overflow-x-auto min-w-0">
				<button
					type="button"
					disabled={loading || currentPath === '/' || isWindowsDriveRoot(currentPath)}
					title={$i18n.t('echo.sftp.parent_dir')}
					class="px-1.5 py-0.5 rounded border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-800 hover:bg-gray-100 dark:hover:bg-gray-700 font-mono text-[11px] shrink-0 disabled:opacity-40 disabled:cursor-not-allowed"
					on:click={() => loadDirectory(getParentRemotePath(currentPath))}
				>
					..
				</button>

				<div class="flex items-center flex-wrap gap-0.5 font-mono text-[11px] min-w-0">
					{#each breadcrumbs as crumb, idx (crumb.path)}
						{#if idx > 0 && breadcrumbs[idx - 1]?.label !== '/'}
							<span class="text-gray-400">/</span>
						{/if}
						<button
							type="button"
							class="px-1 py-0.5 rounded hover:bg-gray-100 dark:hover:bg-gray-800 truncate max-w-36 {idx ===
							breadcrumbs.length - 1
								? 'font-semibold text-gray-900 dark:text-gray-100'
								: 'text-gray-500 dark:text-gray-400'}"
							on:click={() => loadDirectory(crumb.path)}
						>
							{crumb.label}
						</button>
					{/each}
				</div>
			</div>

			{#if mode === 'drawer' && onClose && !embedded}
				<button
					type="button"
					class="p-1 rounded text-gray-500 hover:text-gray-800 dark:text-gray-400 dark:hover:text-gray-100 hover:bg-gray-200/70 dark:hover:bg-gray-800 transition shrink-0"
					aria-label={$i18n.t('echo.sftp.close')}
					title={$i18n.t('echo.sftp.close')}
					on:click={onClose}
				>
					<svg class="w-3.5 h-3.5" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
						<path d="M18 6L6 18M6 6l12 12" />
					</svg>
				</button>
			{/if}
		</div>

		<div class="flex flex-wrap items-center gap-1.5">
			<button
				type="button"
				disabled={loading}
				class="px-2 py-1 rounded-md border border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-800 hover:bg-gray-100 dark:hover:bg-gray-700 text-[11px] font-medium disabled:opacity-50"
				on:click={() => loadDirectory(currentPath)}
			>
				{$i18n.t('echo.sftp.refresh')}
			</button>

			<button
				type="button"
				class="px-2 py-1 rounded-md border text-[11px] font-medium transition {mkdirOpen
					? 'border-amber-500/40 bg-amber-500/15 text-amber-700 dark:text-amber-300'
					: 'border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-800 hover:bg-gray-100 dark:hover:bg-gray-700'}"
				on:click={() => {
					mkdirOpen = !mkdirOpen;
					if (mkdirOpen) {
						uploadOpen = false;
						remoteImportOpen = false;
					}
				}}
			>
				{$i18n.t('echo.sftp.new_folder')}
			</button>

			<button
				type="button"
				class="px-2 py-1 rounded-md border text-[11px] font-medium transition {uploadOpen
					? 'border-amber-500/40 bg-amber-500/15 text-amber-700 dark:text-amber-300'
					: 'border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-800 hover:bg-gray-100 dark:hover:bg-gray-700'}"
				on:click={toggleUploadPanel}
			>
				{$i18n.t('echo.sftp.upload_from_echo')}
			</button>

			<button
				type="button"
				class="px-2 py-1 rounded-md border text-[11px] font-medium transition {remoteImportOpen
					? 'border-emerald-500/40 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
					: 'border-gray-200 dark:border-gray-700 bg-gray-50 dark:bg-gray-800 hover:bg-gray-100 dark:hover:bg-gray-700'}"
				on:click={toggleRemoteImportPanel}
			>
				{$i18n.t('echo.sftp.import_from_remote')}
			</button>

			<span class="ms-auto text-[11px] text-gray-400 dark:text-gray-500 font-mono shrink-0">
				{$i18n.t('echo.sftp.counts_summary', { dirs: dirCount, files: fileCount })}
			</span>
		</div>
	</div>

	<!-- Panneau Importer dans ECHO par chemin distant (SFTP -> Codex) -->
	{#if remoteImportOpen}
		<form
			class="shrink-0 px-2.5 py-2 border-b border-gray-200/80 dark:border-gray-800 bg-emerald-50/40 dark:bg-emerald-950/20 space-y-1.5"
			on:submit|preventDefault={handleRemoteImportToCodex}
		>
			<label class="block space-y-0.5">
				<span class="text-[10px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.sftp.remote_source_label')}
				</span>
				<input
					type="text"
					bind:value={remoteImportPath}
					placeholder={$i18n.t('echo.sftp.remote_source_placeholder')}
					class="w-full px-2 py-1 rounded border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-900 font-mono text-[11px] focus:outline-none focus:ring-1 focus:ring-emerald-500"
				/>
			</label>

			<div class="flex items-center gap-2">
				<label class="inline-flex items-center gap-1 text-[11px]">
					<input type="radio" bind:group={remoteImportWorkspace} value="sandbox" />
					<span>{$i18n.t('echo.sftp.workspace_sandbox')}</span>
				</label>
				<label class="inline-flex items-center gap-1 text-[11px]">
					<input type="radio" bind:group={remoteImportWorkspace} value="main" />
					<span>{$i18n.t('echo.sftp.workspace_main')}</span>
				</label>
			</div>

			<label class="block space-y-0.5">
				<span class="text-[10px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.sftp.local_path_optional_label')}
				</span>
				<input
					type="text"
					bind:value={remoteImportLocalPath}
					placeholder={$i18n.t('echo.sftp.local_path_optional_placeholder')}
					class="w-full px-2 py-1 rounded border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-900 font-mono text-[11px]"
				/>
			</label>

			<label class="inline-flex items-center gap-1 text-[11px] text-gray-600 dark:text-gray-300">
				<input type="checkbox" bind:checked={remoteImportRecursive} class="rounded" />
				<span>{$i18n.t('echo.sftp.recursive_label')}</span>
			</label>

			<div class="flex items-center justify-between gap-2">
				<label class="inline-flex items-center gap-1 text-[11px] text-gray-600 dark:text-gray-300">
					<input type="checkbox" bind:checked={remoteImportOverwrite} class="rounded" />
					<span>{$i18n.t('echo.sftp.overwrite_label')}</span>
				</label>

				<div class="flex items-center gap-1">
					<button
						type="submit"
						disabled={mutating || !remoteImportPath.trim()}
						class="px-2 py-0.5 rounded bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-medium disabled:opacity-50"
					>
						{$i18n.t('echo.sftp.confirm_import_btn')}
					</button>
					<button
						type="button"
						class="px-2 py-0.5 rounded bg-gray-200 dark:bg-gray-700 text-[11px]"
						on:click={() => {
							remoteImportOpen = false;
						}}
					>
						{$i18n.t('echo.sftp.cancel_btn')}
					</button>
				</div>
			</div>
		</form>
	{/if}

	<!-- Formulaire Nouveau dossier -->
	{#if mkdirOpen}
		<form
			class="shrink-0 px-2.5 py-2 border-b border-gray-200/80 dark:border-gray-800 bg-gray-50/70 dark:bg-gray-850/60 flex items-center gap-1.5"
			on:submit|preventDefault={handleCreateFolder}
		>
			<input
				type="text"
				bind:value={newFolderName}
				placeholder={$i18n.t('echo.sftp.new_folder_placeholder')}
				class="flex-1 min-w-0 px-2 py-1 rounded border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-900 text-xs font-mono focus:outline-none focus:ring-1 focus:ring-amber-500"
			/>
			<button
				type="submit"
				disabled={mutating || !newFolderName.trim()}
				class="px-2 py-1 rounded bg-amber-500 hover:bg-amber-600 text-white text-[11px] font-medium disabled:opacity-50"
			>
				{$i18n.t('echo.sftp.create_btn')}
			</button>
			<button
				type="button"
				class="px-2 py-1 rounded bg-gray-200 dark:bg-gray-800 hover:bg-gray-300 dark:hover:bg-gray-700 text-[11px]"
				on:click={() => {
					mkdirOpen = false;
					newFolderName = '';
				}}
			>
				{$i18n.t('echo.sftp.cancel_btn')}
			</button>
		</form>
	{/if}

	<!-- Panneau Envoyer depuis ECHO (Codex -> SFTP) -->
	{#if uploadOpen}
		<div
			class="shrink-0 px-2.5 py-2 border-b border-gray-200/80 dark:border-gray-800 bg-gray-50/70 dark:bg-gray-850/60 space-y-2"
		>
			<label class="inline-flex items-center gap-1 text-[11px] text-gray-600 dark:text-gray-300">
				<input type="checkbox" bind:checked={remoteImportRecursive} class="rounded" />
				<span>{$i18n.t('echo.sftp.recursive_label')}</span>
			</label>

			<div class="flex items-center justify-between gap-2">
				<div class="flex items-center gap-1">
					<button
						type="button"
						class="px-2 py-0.5 rounded text-[11px] font-medium border {uploadWorkspace === 'sandbox'
							? 'bg-amber-500/15 border-amber-500/40 text-amber-700 dark:text-amber-300'
							: 'bg-white dark:bg-gray-900 border-gray-200 dark:border-gray-700 text-gray-600 dark:text-gray-400'}"
						on:click={() => {
							uploadWorkspace = 'sandbox';
							uploadDir = '';
							uploadSelectedLocalPath = '';
							uploadSelectedIsDir = false;
							void loadCodexTree('sandbox', '');
						}}
					>
						{$i18n.t('echo.sftp.workspace_sandbox')}
					</button>
					<button
						type="button"
						class="px-2 py-0.5 rounded text-[11px] font-medium border {uploadWorkspace === 'main'
							? 'bg-amber-500/15 border-amber-500/40 text-amber-700 dark:text-amber-300'
							: 'bg-white dark:bg-gray-900 border-gray-200 dark:border-gray-700 text-gray-600 dark:text-gray-400'}"
						on:click={() => {
							uploadWorkspace = 'main';
							uploadDir = '';
							uploadSelectedLocalPath = '';
							uploadSelectedIsDir = false;
							void loadCodexTree('main', '');
						}}
					>
						{$i18n.t('echo.sftp.workspace_main')}
					</button>
				</div>

				{#if uploadDir}
					<button
						type="button"
						class="px-1.5 py-0.5 rounded border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 font-mono text-[11px]"
						on:click={() => {
							const idx = uploadDir.lastIndexOf('/');
							uploadDir = idx > 0 ? uploadDir.slice(0, idx) : '';
							void loadCodexTree(uploadWorkspace, uploadDir);
						}}
					>
						..
					</button>
				{/if}
			</div>

			<div
				class="max-h-32 overflow-y-auto rounded border border-gray-200 dark:border-gray-800 bg-white dark:bg-gray-900 divide-y divide-gray-100 dark:divide-gray-800/80"
			>
				{#if uploadTreeLoading}
					<div class="flex items-center justify-center py-4">
						<EchoSpinner className="w-4 h-4 text-amber-500" />
					</div>
				{:else if uploadTreeEntries.length === 0}
					<div class="p-2 text-center text-[11px] text-gray-400">
						{$i18n.t('echo.sftp.codex_empty')}
					</div>
				{:else}
					{#each uploadTreeEntries as codexEntry (getCodexEntryPath(codexEntry))}
						{@const cPath = getCodexEntryPath(codexEntry)}
						{@const cName = getCodexEntryName(codexEntry)}
						{@const cDir = isCodexDirEntry(codexEntry)}
						<div
							class="w-full flex items-center justify-between gap-1 px-2 py-1 font-mono text-[11px] hover:bg-gray-100 dark:hover:bg-gray-800 {uploadSelectedLocalPath ===
							cPath
								? 'bg-amber-500/15 text-amber-700 dark:text-amber-300 font-semibold'
								: 'text-gray-700 dark:text-gray-300'}"
						>
							<button
								type="button"
								class="flex-1 min-w-0 text-left flex items-center gap-1.5"
								on:click={() => handleSelectCodexFile(codexEntry)}
							>
								<span class="shrink-0">{cDir ? '📁' : '📄'}</span>
								<span class="truncate">{cName}</span>
							</button>
							{#if cDir}
								<button
									type="button"
									title={$i18n.t('echo.sftp.select_folder_title')}
									class="shrink-0 px-1.5 py-0.5 rounded border border-amber-500/30 bg-amber-500/10 hover:bg-amber-500/20 text-amber-700 dark:text-amber-300 text-[10px] font-medium"
									on:click={() => handleSelectCodexDirForUpload(codexEntry)}
								>
									{$i18n.t('echo.sftp.select_folder_btn')}
								</button>
							{/if}
						</div>
					{/each}
				{/if}
			</div>

			{#if uploadSelectedLocalPath}
				<div class="space-y-1.5">
					<div class="text-[11px] font-mono text-gray-500 dark:text-gray-400 truncate">
						{uploadSelectedIsDir ? '📁 ' : ''}{uploadWorkspace}:/{uploadSelectedLocalPath}
					</div>
					<label class="block space-y-0.5">
						<span class="text-[10px] text-gray-500 dark:text-gray-400">
							{$i18n.t('echo.sftp.remote_target_label')}
						</span>
						<input
							type="text"
							bind:value={uploadRemotePath}
							class="w-full px-2 py-1 rounded border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-900 font-mono text-[11px]"
						/>
					</label>
					<label class="inline-flex items-center gap-1 text-[11px] text-gray-600 dark:text-gray-300">
				<input type="checkbox" bind:checked={remoteImportRecursive} class="rounded" />
				<span>{$i18n.t('echo.sftp.recursive_label')}</span>
			</label>

			<div class="flex items-center justify-between gap-2">
						<label class="inline-flex items-center gap-1.5 text-[11px] text-gray-600 dark:text-gray-300">
							<input type="checkbox" bind:checked={uploadOverwrite} class="rounded" />
							<span>{$i18n.t('echo.sftp.overwrite_label')}</span>
						</label>
						<button
							type="button"
							disabled={mutating}
							class="px-2.5 py-1 rounded bg-amber-500 hover:bg-amber-600 text-white text-[11px] font-medium disabled:opacity-50"
							on:click={handleUploadFromCodex}
						>
							{$i18n.t('echo.sftp.upload_btn')}
						</button>
					</div>
				</div>
			{/if}
		</div>
	{/if}

	<!-- Corps liste SFTP -->
	<div class="flex-1 min-h-0 overflow-y-auto">
		{#if loading}
			<div class="flex items-center justify-center h-32">
				<EchoSpinner className="w-5 h-5 text-amber-500" />
			</div>
		{:else if errorMsg}
			<div class="p-3 text-xs text-red-600 dark:text-red-400 space-y-2">
				<p>{errorMsg}</p>
				<button
					type="button"
					class="px-2 py-1 rounded border border-gray-300 dark:border-gray-700 text-[11px]"
					on:click={() => loadDirectory(currentPath)}
				>
					{$i18n.t('echo.sftp.refresh')}
				</button>
			</div>
		{:else}
			{#if truncated}
				<div
					class="px-2.5 py-1 bg-amber-50 dark:bg-amber-950/30 border-b border-amber-200/70 dark:border-amber-800/40 text-[11px] text-amber-700 dark:text-amber-300"
				>
					{$i18n.t('echo.sftp.truncated_notice', {
						shown: entries.length,
						total: totalEntries
					})}
				</div>
			{/if}

			{#if sortedEntries.length === 0}
				<div class="p-6 text-center text-gray-400 dark:text-gray-500">
					{$i18n.t('echo.sftp.empty_dir')}
				</div>
			{:else}
				<div class="divide-y divide-gray-100 dark:divide-gray-800/80">
					{#each sortedEntries as entry (entry.path)}
						<div class="px-2.5 py-1.5 hover:bg-gray-50 dark:hover:bg-gray-800/50 space-y-1.5">
							{#if renamingPath === entry.path}
								<form
									class="flex items-center gap-1"
									on:submit|preventDefault={() => handleConfirmRename(entry)}
								>
									<input
										type="text"
										bind:value={renameValue}
										class="flex-1 min-w-0 px-1.5 py-0.5 rounded border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-900 font-mono text-[11px]"
									/>
									<button
										type="submit"
										disabled={mutating || !renameValue.trim()}
										class="px-1.5 py-0.5 rounded bg-amber-500 text-white text-[10px] font-medium"
									>
										✓
									</button>
									<button
										type="button"
										class="px-1.5 py-0.5 rounded bg-gray-200 dark:bg-gray-700 text-[10px]"
										on:click={() => {
											renamingPath = '';
										}}
									>
										✕
									</button>
								</form>
							{:else}
								<label class="inline-flex items-center gap-1 text-[11px] text-gray-600 dark:text-gray-300">
				<input type="checkbox" bind:checked={remoteImportRecursive} class="rounded" />
				<span>{$i18n.t('echo.sftp.recursive_label')}</span>
			</label>

			<div class="flex items-center justify-between gap-2">
									{#if entry.is_dir}
										<button
											type="button"
											class="min-w-0 flex-1 flex items-center gap-1.5 text-left font-medium text-gray-800 dark:text-gray-200 hover:text-amber-600 dark:hover:text-amber-300"
											on:click={() => loadDirectory(entry.path)}
										>
											<span class="shrink-0">📁</span>
											<span class="truncate font-mono">{entry.name}{entry.is_link ? ' →' : ''}</span>
										</button>
									{:else}
										<div class="min-w-0 flex-1 flex items-center gap-1.5 text-gray-700 dark:text-gray-300">
											<span class="shrink-0">📄</span>
											<span class="truncate font-mono">{entry.name}{entry.is_link ? ' →' : ''}</span>
											<span class="shrink-0 text-[10px] text-gray-400 font-mono">
												{formatBytes(entry.size)}
											</span>
										</div>
									{/if}

									<div class="shrink-0 flex items-center gap-1">
										{#if confirmDeletePath === entry.path}
											<button
												type="button"
												disabled={mutating}
												class="px-1.5 py-0.5 rounded bg-red-600 hover:bg-red-700 text-white text-[10px] font-medium"
												on:click={() => handleConfirmDelete(entry)}
											>
												{$i18n.t('echo.sftp.confirm_delete_btn')}
											</button>
											<button
												type="button"
												class="px-1.5 py-0.5 rounded bg-gray-200 dark:bg-gray-700 text-[10px]"
												on:click={() => {
													confirmDeletePath = '';
												}}
											>
												{$i18n.t('echo.sftp.cancel_btn')}
											</button>
										{:else}
											<button
												type="button"
												class="px-1.5 py-0.5 rounded border border-emerald-500/30 bg-emerald-500/10 hover:bg-emerald-500/20 text-emerald-700 dark:text-emerald-300 text-[10px] font-medium"
												on:click={() => openImportForm(entry)}
											>
												{$i18n.t('echo.sftp.import_btn')}
											</button>
											<button
												type="button"
												title={$i18n.t('echo.sftp.rename_btn')}
												class="px-1.5 py-0.5 rounded border border-gray-200 dark:border-gray-700 hover:bg-gray-200/70 dark:hover:bg-gray-700 text-gray-600 dark:text-gray-300 text-[10px]"
												on:click={() => startRename(entry)}
											>
												✎
											</button>
											<button
												type="button"
												title={$i18n.t('echo.sftp.delete_btn')}
												class="px-1.5 py-0.5 rounded border border-red-500/25 hover:bg-red-500/15 text-red-600 dark:text-red-400 text-[10px]"
												on:click={() => {
													confirmDeletePath = entry.path;
													importEntry = null;
													renamingPath = '';
												}}
											>
												🗑
											</button>
										{/if}
									</div>
								</div>
							{/if}

							{#if importEntry?.path === entry.path}
								<div
									class="p-2 rounded-lg border border-emerald-500/30 bg-emerald-50/40 dark:bg-emerald-950/20 space-y-1.5"
								>
									<div class="flex items-center gap-2">
										<label class="inline-flex items-center gap-1 text-[11px]">
											<input type="radio" bind:group={importWorkspace} value="sandbox" />
											<span>{$i18n.t('echo.sftp.workspace_sandbox')}</span>
										</label>
										<label class="inline-flex items-center gap-1 text-[11px]">
											<input type="radio" bind:group={importWorkspace} value="main" />
											<span>{$i18n.t('echo.sftp.workspace_main')}</span>
										</label>
									</div>

									<label class="block space-y-0.5">
										<span class="text-[10px] text-gray-500 dark:text-gray-400">
											{$i18n.t('echo.sftp.local_path_label')}
										</span>
										<input
											type="text"
											bind:value={importLocalPath}
											class="w-full px-2 py-1 rounded border border-gray-300 dark:border-gray-700 bg-white dark:bg-gray-900 font-mono text-[11px]"
										/>
									</label>

									<label class="inline-flex items-center gap-1 text-[11px] text-gray-600 dark:text-gray-300">
				<input type="checkbox" bind:checked={remoteImportRecursive} class="rounded" />
				<span>{$i18n.t('echo.sftp.recursive_label')}</span>
			</label>

			<div class="flex items-center justify-between gap-2">
										<label class="inline-flex items-center gap-1 text-[11px] text-gray-600 dark:text-gray-300">
											<input type="checkbox" bind:checked={importOverwrite} class="rounded" />
											<span>{$i18n.t('echo.sftp.overwrite_label')}</span>
										</label>

										<div class="flex items-center gap-1">
											<button
												type="button"
												disabled={mutating}
												class="px-2 py-0.5 rounded bg-emerald-600 hover:bg-emerald-700 text-white text-[11px] font-medium disabled:opacity-50"
												on:click={handleConfirmImport}
											>
												{$i18n.t('echo.sftp.confirm_import_btn')}
											</button>
											<button
												type="button"
												class="px-2 py-0.5 rounded bg-gray-200 dark:bg-gray-700 text-[11px]"
												on:click={() => {
													importEntry = null;
												}}
											>
												{$i18n.t('echo.sftp.cancel_btn')}
											</button>
										</div>
									</div>
								</div>
							{/if}
						</div>
					{/each}
				</div>
			{/if}
		{/if}
	</div>
</div>
