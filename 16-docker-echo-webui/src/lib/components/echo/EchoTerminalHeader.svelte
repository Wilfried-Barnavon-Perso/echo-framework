<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { getContext, onDestroy } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';
	import EchoTooltip from '$lib/components/echo/ui/EchoTooltip.svelte';
	import { copyToClipboard } from '$lib/utils';
	import type { EchoRemotePermissions, EchoSshHostCapabilities } from '$lib/apis/echo';

	export let sessionId = '';
	export let terminalName = '';
	export let terminalMode: 'local' | 'ssh' | 'windows' = 'local';
	export let terminalTarget = '';
	export let agentLocked = false;
	export let closed = false;
	export let onToggleLock: ((nextLocked: boolean) => Promise<void> | void) | null = null;
	export let remotePermissions: EchoRemotePermissions | null = null;
	export let remotePermissionsOverridden = false;
	export let onUpdateRemotePermissions:
		| ((patch: Partial<EchoRemotePermissions>) => Promise<void> | void)
		| null = null;
	export let onResetRemotePermissions: (() => Promise<void> | void) | null = null;
	export let sshViewMode: 'ssh' | 'split' | 'sftp' = 'ssh';
	export let onChangeSshViewMode: ((mode: 'ssh' | 'split' | 'sftp') => void) | null = null;
	export let sshCapabilities: EchoSshHostCapabilities | null = null;
	export let probingCapabilities = false;
	export let onProbeCapabilities: (() => Promise<void> | void) | null = null;

	const i18n: Writable<i18nType> = getContext('i18n');

	let toggling = false;
	let copied = false;
	let copiedTimer: ReturnType<typeof setTimeout> | null = null;
	let permsMenuOpen = false;
	let permsMenuWrapper: HTMLDivElement | null = null;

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

	$: shortSessionId = sessionId ? sessionId.replace(/^(term_|ssht_|wint_)/, '').slice(0, 8) : '';
	$: effectivePerms = remotePermissions ?? {
		ssh_read: true,
		ssh_exec: !agentLocked,
		sftp_ro: true,
		sftp_rw: false
	};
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
	$: sshDisabled = sshCapabilities?.ssh === false;
	$: sftpDisabled = sshCapabilities?.sftp === false;
	$: splitDisabled = sshDisabled || sftpDisabled;
	$: showClosedBadge =
		(terminalMode !== 'ssh' && closed) || (terminalMode === 'ssh' && sshDisabled && sftpDisabled);
	$: sshViewTooltip = sshDisabled
		? sshCapabilities?.ssh_error || $i18n.t('echo.terminal.ssh_unavailable_tooltip')
		: $i18n.t('echo.terminal.view_ssh_tooltip');
	$: sftpViewTooltip = sftpDisabled
		? sshCapabilities?.sftp_error || $i18n.t('echo.terminal.sftp_unavailable_tooltip')
		: $i18n.t('echo.terminal.view_sftp_tooltip');
	$: splitViewTooltip = splitDisabled
		? [
				sshDisabled
					? sshCapabilities?.ssh_error || $i18n.t('echo.terminal.ssh_unavailable_tooltip')
					: '',
				sftpDisabled
					? sshCapabilities?.sftp_error || $i18n.t('echo.terminal.sftp_unavailable_tooltip')
					: ''
			]
				.filter(Boolean)
				.join(' · ') || $i18n.t('echo.terminal.split_unavailable_tooltip')
		: $i18n.t('echo.terminal.view_split_tooltip');
	$: if (showClosedBadge || terminalMode !== 'ssh') {
		permsMenuOpen = false;
	}

	const copySessionId = async () => {
		if (!sessionId) return;
		const ok = await copyToClipboard(sessionId);
		if (ok) {
			copied = true;
			toast.success($i18n.t('echo.terminal.id_copied_toast', { id: sessionId }));
			if (copiedTimer !== null) {
				clearTimeout(copiedTimer);
			}
			copiedTimer = setTimeout(() => {
				copied = false;
				copiedTimer = null;
			}, 1500);
		} else {
			toast.error($i18n.t('echo.terminal.id_copy_error'));
		}
	};

	const handleToggleLock = async () => {
		if (toggling || !sessionId || !onToggleLock) return;
		toggling = true;
		try {
			await onToggleLock(!agentLocked);
		} finally {
			toggling = false;
		}
	};

	$: canManageRemotePerms = Boolean(onUpdateRemotePermissions || (sessionId && onToggleLock));

	const canToggleRemotePerm = (key: keyof EchoRemotePermissions): boolean => {
		if (onUpdateRemotePermissions) return true;
		return key === 'ssh_exec' && Boolean(sessionId && onToggleLock);
	};

	const handleToggleRemotePerm = async (key: keyof EchoRemotePermissions) => {
		if (toggling || !canToggleRemotePerm(key)) return;
		toggling = true;
		try {
			if (onUpdateRemotePermissions) {
				await onUpdateRemotePermissions({ [key]: !effectivePerms[key] });
			} else if (key === 'ssh_exec' && sessionId && onToggleLock) {
				await onToggleLock(effectivePerms.ssh_exec);
			}
		} finally {
			toggling = false;
		}
	};

	const handleResetRemotePermissions = async () => {
		if (toggling || !remotePermissionsOverridden || !onResetRemotePermissions) return;
		toggling = true;
		try {
			await onResetRemotePermissions();
		} finally {
			toggling = false;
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

	onDestroy(() => {
		if (copiedTimer !== null) {
			clearTimeout(copiedTimer);
			copiedTimer = null;
		}
	});
</script>

<svelte:window on:click={handleWindowClick} on:keydown={handleWindowKeydown} />

<div
	class="h-7 shrink-0 px-2.5 border-b border-gray-200/70 dark:border-gray-800/80 bg-gray-50/70 dark:bg-gray-900/50 flex items-center justify-between gap-2 text-xs select-none {showClosedBadge
		? 'opacity-60 grayscale'
		: ''}"
>
	<div class="min-w-0 flex items-center gap-1.5">
		{#if terminalMode === 'ssh'}
			<EchoTooltip
				content={terminalTarget
					? $i18n.t('echo.terminal.ssh_session_target', { target: terminalTarget })
					: $i18n.t('echo.terminal.ssh_session_remote')}
				className="inline-flex shrink-0"
			>
				<span
					class="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-semibold bg-amber-500/15 text-amber-700 dark:text-amber-300 border border-amber-500/25"
				>
					SSH
				</span>
			</EchoTooltip>
			{#if terminalTarget}
				<span
					class="text-[11px] font-mono text-gray-500 dark:text-gray-400 truncate max-w-44"
					title={terminalTarget}
				>
					{terminalTarget}
				</span>
			{/if}
		{:else if terminalMode === 'windows'}
			<span
				class="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-semibold bg-teal-500/15 text-teal-700 dark:text-teal-300 border border-teal-500/25 shrink-0"
				title={terminalTarget || $i18n.t('echo.terminal.pty_badge')}
			>
				{$i18n.t('echo.terminal.pty_badge')}
			</span>
			{#if terminalTarget}
				<span
					class="text-[11px] font-mono text-gray-500 dark:text-gray-400 truncate max-w-44"
					title={terminalTarget}
				>
					{terminalTarget}
				</span>
			{/if}
		{:else}
			<EchoTooltip content={$i18n.t('echo.terminal.local_env_tooltip')} className="inline-flex shrink-0">
				<span
					class="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-semibold bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border border-emerald-500/20"
				>
					{$i18n.t('echo.terminal.local_badge')}
				</span>
			</EchoTooltip>
		{/if}

		<span class="font-medium text-gray-700 dark:text-gray-200 truncate">
			{terminalName ||
				(terminalMode === 'ssh'
					? 'SSH'
					: terminalMode === 'windows'
						? $i18n.t('echo.terminal.pty_default_name')
						: $i18n.t('echo.terminal.default_name'))}
		</span>

		{#if sessionId}
			<EchoTooltip
				content={copied
					? $i18n.t('echo.terminal.id_copied_tooltip')
					: $i18n.t('echo.terminal.copy_full_id_tooltip', { id: sessionId })}
				className="inline-flex shrink-0"
			>
				<button
					type="button"
					class="px-1.5 py-0.5 rounded font-mono text-[10px] bg-gray-200/70 dark:bg-gray-800 text-gray-600 dark:text-gray-300 hover:bg-gray-300/70 dark:hover:bg-gray-700 transition"
					on:click={copySessionId}
				>
					{copied ? `✓ ${$i18n.t('echo.terminal.copied_badge')}` : `#${shortSessionId}`}
				</button>
			</EchoTooltip>
		{/if}
	</div>

	<div class="shrink-0 flex items-center gap-1.5">
		{#if showClosedBadge}
			{#if terminalMode === 'ssh' && onProbeCapabilities}
				<EchoTooltip
					content={$i18n.t('echo.terminal.probe_tooltip')}
					placement="bottom"
					className="inline-flex shrink-0"
				>
					<button
						type="button"
						disabled={probingCapabilities}
						aria-label={$i18n.t('echo.terminal.probe_tooltip')}
						class="inline-flex items-center justify-center p-1 rounded text-[11px] font-medium border border-gray-300/70 dark:border-gray-700 bg-gray-100 dark:bg-gray-800 text-gray-700 dark:text-gray-300 hover:bg-gray-200/70 dark:hover:bg-gray-700/70 transition disabled:opacity-50 disabled:cursor-not-allowed"
						on:click={() => onProbeCapabilities?.()}
					>
						<span class="inline-block leading-none {probingCapabilities ? 'animate-spin' : ''}">↻</span>
					</button>
				</EchoTooltip>
			{/if}
			<span
				class="inline-flex items-center px-2 py-0.5 rounded text-[11px] font-medium border border-gray-300/70 dark:border-gray-700 bg-gray-200/60 dark:bg-gray-800/70 text-gray-500 dark:text-gray-400"
			>
				{$i18n.t('echo.terminal.closed_badge')}
			</span>
		{:else if terminalMode === 'ssh'}
			{#if onChangeSshViewMode}
				<div
					class="inline-flex items-center rounded border border-gray-300/70 dark:border-gray-700 bg-gray-100/80 dark:bg-gray-800/80 p-0.5"
					role="group"
					aria-label={$i18n.t('echo.terminal.view_mode_group')}
				>
					<EchoTooltip content={sshViewTooltip} placement="bottom" className="inline-flex">
						<button
							type="button"
							disabled={sshDisabled}
							aria-pressed={sshViewMode === 'ssh'}
							class="px-1.5 py-0.5 rounded-[3px] text-[10px] font-medium transition disabled:opacity-40 disabled:cursor-not-allowed {sshViewMode === 'ssh'
								? 'bg-amber-500/20 text-amber-800 dark:text-amber-200'
								: 'text-gray-600 dark:text-gray-300 hover:bg-gray-200/70 dark:hover:bg-gray-700/70'}"
							on:click={() => onChangeSshViewMode?.('ssh')}
						>
							{$i18n.t('echo.terminal.view_ssh')}
						</button>
					</EchoTooltip>
					<EchoTooltip content={splitViewTooltip} placement="bottom" className="inline-flex">
						<button
							type="button"
							disabled={splitDisabled}
							aria-pressed={sshViewMode === 'split'}
							class="px-1.5 py-0.5 rounded-[3px] text-[10px] font-medium transition disabled:opacity-40 disabled:cursor-not-allowed {sshViewMode === 'split'
								? 'bg-amber-500/20 text-amber-800 dark:text-amber-200'
								: 'text-gray-600 dark:text-gray-300 hover:bg-gray-200/70 dark:hover:bg-gray-700/70'}"
							on:click={() => onChangeSshViewMode?.('split')}
						>
							{$i18n.t('echo.terminal.view_split')}
						</button>
					</EchoTooltip>
					<EchoTooltip content={sftpViewTooltip} placement="bottom" className="inline-flex">
						<button
							type="button"
							disabled={sftpDisabled}
							aria-pressed={sshViewMode === 'sftp'}
							class="px-1.5 py-0.5 rounded-[3px] text-[10px] font-medium transition disabled:opacity-40 disabled:cursor-not-allowed {sshViewMode === 'sftp'
								? 'bg-amber-500/20 text-amber-800 dark:text-amber-200'
								: 'text-gray-600 dark:text-gray-300 hover:bg-gray-200/70 dark:hover:bg-gray-700/70'}"
							on:click={() => onChangeSshViewMode?.('sftp')}
						>
							{$i18n.t('echo.terminal.view_sftp')}
						</button>
					</EchoTooltip>
				</div>
			{/if}

			{#if onProbeCapabilities}
				<EchoTooltip
					content={$i18n.t('echo.terminal.probe_tooltip')}
					placement="bottom"
					className="inline-flex shrink-0"
				>
					<button
						type="button"
						disabled={probingCapabilities}
						aria-label={$i18n.t('echo.terminal.probe_tooltip')}
						class="inline-flex items-center justify-center p-1 rounded text-[11px] font-medium border border-gray-300/70 dark:border-gray-700 bg-gray-100 dark:bg-gray-800 text-gray-700 dark:text-gray-300 hover:bg-gray-200/70 dark:hover:bg-gray-700/70 transition disabled:opacity-50 disabled:cursor-not-allowed"
						on:click={() => onProbeCapabilities?.()}
					>
						<span class="inline-block leading-none {probingCapabilities ? 'animate-spin' : ''}">↻</span>
					</button>
				</EchoTooltip>
			{/if}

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
					{#if remotePermissionsOverridden}
						<span class="text-amber-500 font-bold" aria-hidden="true">*</span>
					{/if}
				</button>

				{#if permsMenuOpen}
					<div
						class="absolute right-0 top-full mt-1 z-30 w-72 rounded-xl border border-gray-200 dark:border-gray-700 bg-white dark:bg-gray-900 shadow-lg p-3 space-y-2.5 text-xs"
					>
						<div class="flex items-center justify-between gap-2 pb-1.5 border-b border-gray-200/80 dark:border-gray-800">
							<span class="font-semibold text-gray-900 dark:text-gray-100 truncate">
								{$i18n.t('echo.remote_perms.chat_title')}
							</span>
							<span
								class="px-1.5 py-0.5 rounded text-[10px] font-medium shrink-0 {remotePermissionsOverridden
									? 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
									: 'bg-gray-100 dark:bg-gray-800 text-gray-500 dark:text-gray-400'}"
							>
								{remotePermissionsOverridden
									? $i18n.t('echo.remote_perms.overridden_badge')
									: $i18n.t('echo.remote_perms.default_badge')}
							</span>
						</div>

						<div class="space-y-2">
							{#each REMOTE_PERM_ITEMS as item (item.key)}
								{@const enabled = effectivePerms[item.key]}
								{@const allowed = Boolean(
									onUpdateRemotePermissions || (item.key === 'ssh_exec' && sessionId && onToggleLock)
								)}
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
										disabled={toggling || !canManageRemotePerms || !allowed}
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
								disabled={toggling || !remotePermissionsOverridden || !onResetRemotePermissions}
								class="px-2 py-1 rounded-md text-[11px] font-medium bg-gray-100 dark:bg-gray-800 hover:bg-gray-200 dark:hover:bg-gray-700 text-gray-700 dark:text-gray-300 transition disabled:opacity-45 disabled:cursor-not-allowed"
								on:click={handleResetRemotePermissions}
							>
								{$i18n.t('echo.remote_perms.reset_default')}
							</button>
						</div>
					</div>
				{/if}
			</div>
		{:else}
			<EchoTooltip
				content={agentLocked
					? $i18n.t('echo.terminal.locked_tooltip')
					: $i18n.t('echo.terminal.unlocked_tooltip')}
				placement="left"
				className="inline-flex shrink-0"
			>
				<button
					type="button"
					disabled={toggling || !sessionId || !onToggleLock}
					class="inline-flex items-center gap-1 px-2 py-0.5 rounded text-[11px] font-medium border transition disabled:opacity-50 disabled:cursor-not-allowed {agentLocked
						? 'bg-amber-500/15 text-amber-700 dark:text-amber-300 border-amber-500/30 hover:bg-amber-500/25'
						: 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border-emerald-500/25 hover:bg-emerald-500/20'}"
					on:click={handleToggleLock}
				>
					{#if agentLocked}
						<span>🔒 {$i18n.t('echo.terminal.read_only_badge')}</span>
					{:else}
						<span>🔓 {$i18n.t('echo.terminal.agent_allowed_badge')}</span>
					{/if}
				</button>
			</EchoTooltip>
		{/if}
	</div>
</div>
