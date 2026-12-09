<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { getContext, onDestroy } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { toast } from 'svelte-sonner';
	import Tooltip from '$lib/components/common/Tooltip.svelte';

	export let sessionId = '';
	export let terminalName = '';
	export let terminalMode: 'local' | 'ssh' | 'windows' = 'local';
	export let terminalTarget = '';
	export let agentLocked = false;
	export let closed = false;
	export let onToggleLock: ((nextLocked: boolean) => Promise<void> | void) | null = null;

	const i18n: Writable<i18nType> = getContext('i18n');

	let toggling = false;
	let copied = false;
	let copiedTimer: ReturnType<typeof setTimeout> | null = null;

	$: shortSessionId = sessionId ? sessionId.replace(/^(term_|ssht_|wint_)/, '').slice(0, 8) : '';

	const copySessionId = async () => {
		if (!sessionId) return;
		try {
			await navigator.clipboard.writeText(sessionId);
			copied = true;
			toast.success($i18n.t('echo.terminal.id_copied_toast', { id: sessionId }));
			if (copiedTimer !== null) {
				clearTimeout(copiedTimer);
			}
			copiedTimer = setTimeout(() => {
				copied = false;
				copiedTimer = null;
			}, 1500);
		} catch {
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

	onDestroy(() => {
		if (copiedTimer !== null) {
			clearTimeout(copiedTimer);
			copiedTimer = null;
		}
	});
</script>

<div
	class="h-7 shrink-0 px-2.5 border-b border-gray-200/70 dark:border-gray-800/80 bg-gray-50/70 dark:bg-gray-900/50 flex items-center justify-between gap-2 text-xs select-none {closed
		? 'opacity-60 grayscale'
		: ''}"
>
	<div class="min-w-0 flex items-center gap-1.5">
		{#if terminalMode === 'ssh'}
			<Tooltip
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
			</Tooltip>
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
			<Tooltip content={$i18n.t('echo.terminal.local_env_tooltip')} className="inline-flex shrink-0">
				<span
					class="inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-semibold bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border border-emerald-500/20"
				>
					{$i18n.t('echo.terminal.local_badge')}
				</span>
			</Tooltip>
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
			<Tooltip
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
			</Tooltip>
		{/if}
	</div>

	<div class="shrink-0 flex items-center">
		{#if closed}
			<span
				class="inline-flex items-center px-2 py-0.5 rounded text-[11px] font-medium border border-gray-300/70 dark:border-gray-700 bg-gray-200/60 dark:bg-gray-800/70 text-gray-500 dark:text-gray-400"
			>
				{$i18n.t('echo.terminal.closed_badge')}
			</span>
		{:else}
			<Tooltip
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
			</Tooltip>
		{/if}
	</div>
</div>
