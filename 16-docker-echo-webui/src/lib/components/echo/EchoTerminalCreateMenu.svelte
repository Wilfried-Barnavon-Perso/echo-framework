<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { browser } from '$app/environment';
	import { getContext, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import EchoIcon from '$lib/components/echo/ui/EchoIcon.svelte';
	import EchoDropdownSub from '$lib/components/echo/ui/EchoDropdownSub.svelte';
	import EchoHotkeyHint from '$lib/components/echo/ui/EchoHotkeyHint.svelte';
	import EchoTooltip from '$lib/components/echo/ui/EchoTooltip.svelte';
	import type { EchoSshTargetItem } from '$lib/apis/echo';
	import {
		echoDesktopDevices,
		echoSshTargets,
		refreshEchoDesktopDevices,
		refreshEchoSshTargets
	} from '$lib/stores/echo';

	interface EchoTerminalCreateOpts {
		mode?: 'local' | 'ssh' | 'windows';
		accountId?: string;
		name?: string;
		target?: string;
	}

	export let variant: 'pill' | 'menu' = 'menu';
	export let clickable = true;
	export let windowsClickable = true;
	export let disabledReason = '';
	export let onCreate: (opts?: EchoTerminalCreateOpts) => void = () => {};
	export let onConfigureSsh: (() => void) | null = null;
	export let onConfigureDesktops: (() => void) | null = null;
	export let onCloseMenu: (() => void) | null = null;

	const i18n: Writable<i18nType> = getContext('i18n');

	const formatTarget = (item: EchoSshTargetItem): string =>
		`${item.user}@${item.host}:${item.port}`;

	const createSshPayload = (item: EchoSshTargetItem): EchoTerminalCreateOpts => ({
		mode: 'ssh',
		accountId: item.account_id,
		name: item.account_id,
		target: formatTarget(item)
	});

	const getSshTargetTooltip = (item: EchoSshTargetItem): string => {
		const base = `${formatTarget(item)}${item.description ? ` — ${item.description}` : ''}`;
		const caps = item.capabilities;
		if (!caps) return base;
		const details: string[] = [];
		if (caps.ssh === false) {
			details.push(
				$i18n.t('echo.terminal.cap_ssh_unavailable', {
					error: caps.ssh_error || $i18n.t('echo.terminal.cap_unavailable_generic')
				})
			);
		}
		if (caps.sftp === false) {
			details.push(
				$i18n.t('echo.terminal.cap_sftp_unavailable', {
					error: caps.sftp_error || $i18n.t('echo.terminal.cap_unavailable_generic')
				})
			);
		}
		return details.length > 0 ? `${base} (${details.join(' · ')})` : base;
	};

	const getCapBadgeClass = (state: boolean | null | undefined): string => {
		if (state === true) {
			return 'border-emerald-500/30 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300';
		}
		if (state === false) {
			return 'border-gray-300/60 dark:border-gray-700 bg-gray-100/70 dark:bg-gray-800/70 text-gray-400 dark:text-gray-500 line-through opacity-75';
		}
		return 'border-gray-300/60 dark:border-gray-700 bg-gray-100/70 dark:bg-gray-800/70 text-gray-500 dark:text-gray-400';
	};

	onMount(() => {
		void refreshEchoSshTargets();
		void refreshEchoDesktopDevices();
	});

	$: if (browser && clickable) {
		void refreshEchoSshTargets();
	}

	$: if (browser && windowsClickable) {
		void refreshEchoDesktopDevices();
	}
</script>

{#if variant === 'pill'}
	{#if clickable}
		<button
			type="button"
			class="inline-flex items-center gap-1.5 rounded-lg border border-gray-200 bg-white/80 px-3 py-1.5 text-xs font-medium text-gray-700 transition hover:bg-gray-100 dark:border-gray-800 dark:bg-gray-900/70 dark:text-gray-200 dark:hover:bg-gray-800"
			on:click={() => onCreate({ mode: 'local' })}
		>
			<EchoIcon name="terminal" size={14} />
			<span>{$i18n.t('echo.terminal.local_terminal')}</span>
		</button>
		{#if $echoSshTargets.length > 0}
			{#each $echoSshTargets as targetItem (targetItem.account_id)}
				{@const caps = targetItem.capabilities}
				{@const bothUnavailable = caps?.ssh === false && caps?.sftp === false}
				<EchoTooltip content={getSshTargetTooltip(targetItem)} className="inline-flex">
					<button
						type="button"
						class="inline-flex items-center gap-1.5 rounded-lg border px-3 py-1.5 text-xs font-medium transition {bothUnavailable
							? 'border-gray-300/70 bg-gray-100/70 text-gray-500 hover:bg-gray-200/70 dark:border-gray-700 dark:bg-gray-900/50 dark:text-gray-400 dark:hover:bg-gray-800/70'
							: 'border-amber-500/30 bg-amber-500/10 text-amber-800 hover:bg-amber-500/20 dark:border-amber-500/25 dark:bg-amber-950/30 dark:text-amber-200 dark:hover:bg-amber-900/40'}"
						on:click={() => onCreate(createSshPayload(targetItem))}
					>
						<EchoIcon name="terminal" size={14} />
						<span>SSH · {targetItem.account_id}</span>
						{#if caps}
							<span class="inline-flex items-center gap-0.5 ms-0.5">
								<span class="px-1 rounded border text-[9px] font-semibold {getCapBadgeClass(caps.ssh)}">
									SSH
								</span>
								<span class="px-1 rounded border text-[9px] font-semibold {getCapBadgeClass(caps.sftp)}">
									SFTP
								</span>
							</span>
						{/if}
					</button>
				</EchoTooltip>
			{/each}
		{:else if onConfigureSsh}
			<button
				type="button"
				class="inline-flex items-center gap-1.5 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-1.5 text-xs font-medium text-amber-800 transition hover:bg-amber-500/20 dark:border-amber-500/25 dark:bg-amber-950/30 dark:text-amber-200 dark:hover:bg-amber-900/40"
				on:click={onConfigureSsh}
			>
				<EchoIcon name="terminal" size={14} />
				<span>{$i18n.t('echo.terminal.ssh_terminal_ellipsis')}</span>
			</button>
		{/if}
	{/if}
	{#if windowsClickable}
		{#each $echoDesktopDevices.filter(
			(dev) => dev.online && dev.mode !== 'local_only' && !dev.session_locked
		) as dev (dev.device_id)}
			<EchoTooltip content={dev.os_info || `${dev.name} (PowerShell)`} className="inline-flex">
				<button
					type="button"
					class="inline-flex items-center gap-1.5 rounded-lg border border-teal-500/30 bg-teal-500/10 px-3 py-1.5 text-xs font-medium text-teal-800 transition hover:bg-teal-500/20 dark:border-teal-500/25 dark:bg-teal-950/30 dark:text-teal-200 dark:hover:bg-teal-900/40"
					on:click={() =>
						onCreate({
							mode: 'windows',
							accountId: dev.device_id,
							name: dev.name,
							target: `${dev.name} (PowerShell)`
						})}
				>
					<EchoIcon name="terminal" size={14} />
					<span>PTY · {dev.name}</span>
				</button>
			</EchoTooltip>
		{/each}
	{/if}
{:else}
	{#if clickable}
		<button type="button" on:click={() => onCreate({ mode: 'local' })}>
			<EchoIcon name="terminal" size={14} />
			<span class="flex-1 text-start">{$i18n.t('echo.terminal.new_local_terminal')}</span>
			<EchoHotkeyHint name="newTerminal" className="ms-auto" />
		</button>
	{:else}
		<EchoTooltip
			content={disabledReason}
			placement="left"
			className="flex w-full [&>button]:flex [&>button]:w-full [&>button]:h-[1.6875rem] [&>button]:items-center [&>button]:gap-2 [&>button]:rounded-xl! [&>button]:px-2! [&>button]:text-[0.8125rem] [&>button_svg]:size-3.5"
		>
			<button
				type="button"
				disabled
				aria-disabled="true"
				class="opacity-45 cursor-not-allowed text-gray-400 dark:text-gray-500"
				on:click|preventDefault|stopPropagation
			>
				<EchoIcon name="terminal" size={14} />
				<span class="flex-1 text-start">{$i18n.t('echo.terminal.new_local_terminal')}</span>
				<EchoHotkeyHint name="newTerminal" className="ms-auto" />
			</button>
		</EchoTooltip>
	{/if}

	<EchoDropdownSub maxWidth={280}>
		<button
			slot="trigger"
			type="button"
			role="menuitem"
			class="flex h-[1.6875rem] w-full items-center gap-2 rounded-xl px-2 text-[0.8125rem] hover:bg-gray-50/60 dark:hover:bg-gray-800/60"
		>
			<EchoIcon name="terminal" size={14} />
			<span class="flex-1 text-start truncate">{$i18n.t('echo.terminal.ssh_menu_group')}</span>
			<EchoIcon name="chevron-right" size={13} class="ms-auto text-gray-400" />
		</button>
		{#if $echoSshTargets.length > 0}
			{#each $echoSshTargets as targetItem (targetItem.account_id)}
				{@const caps = targetItem.capabilities}
				{@const bothUnavailable = caps?.ssh === false && caps?.sftp === false}
				<button
					type="button"
					disabled={!clickable}
					aria-disabled={!clickable}
					title={!clickable ? disabledReason : getSshTargetTooltip(targetItem)}
					class={!clickable
						? 'opacity-45 cursor-not-allowed text-gray-400 dark:text-gray-500'
						: bothUnavailable
							? 'opacity-65 text-gray-500 dark:text-gray-400'
							: ''}
					on:click={() => {
						if (!clickable) return;
						onCreate(createSshPayload(targetItem));
						onCloseMenu?.();
					}}
				>
					<EchoIcon name="terminal" size={14} />
					<span class="truncate text-start font-medium">{targetItem.account_id}</span>
					<span
						class="text-[11px] text-gray-400 truncate {caps ? 'max-w-20' : 'ms-auto max-w-28'}"
					>
						{targetItem.user}@{targetItem.host}
					</span>
					{#if caps}
						<span class="ms-auto shrink-0 inline-flex items-center gap-0.5">
							<span class="px-1 rounded border text-[9px] font-semibold {getCapBadgeClass(caps.ssh)}">
								SSH
							</span>
							<span class="px-1 rounded border text-[9px] font-semibold {getCapBadgeClass(caps.sftp)}">
								SFTP
							</span>
						</span>
					{/if}
				</button>
			{/each}
		{:else}
			<button
				type="button"
				disabled
				class="opacity-50 cursor-not-allowed text-gray-400 dark:text-gray-500"
			>
				<span class="flex-1 text-start truncate">{$i18n.t('echo.terminal.no_ssh_hosts')}</span>
			</button>
		{/if}
		{#if onConfigureSsh}
			<hr />
			<button
				type="button"
				on:click={() => {
					onConfigureSsh?.();
					onCloseMenu?.();
				}}
			>
				<EchoIcon name="terminal" size={14} />
				<span class="flex-1 text-start">{$i18n.t('echo.terminal.configure_ssh_host')}</span>
				<span class="text-[11px] text-gray-400 ms-auto"
					>{$i18n.t('echo.terminal.workspace_hint')}</span
				>
			</button>
		{/if}
	</EchoDropdownSub>

	<EchoDropdownSub maxWidth={240}>
		<button
			slot="trigger"
			type="button"
			role="menuitem"
			class="flex h-[1.6875rem] w-full items-center gap-2 rounded-xl px-2 text-[0.8125rem] hover:bg-gray-50/60 dark:hover:bg-gray-800/60"
		>
			<EchoIcon name="terminal" size={14} />
			<span class="flex-1 text-start truncate">{$i18n.t('echo.terminal.pty_menu_group')}</span>
			<EchoIcon name="chevron-right" size={13} class="ms-auto text-gray-400" />
		</button>
		{#if $echoDesktopDevices.length > 0}
			{#each $echoDesktopDevices as dev (dev.device_id)}
				{@const canOpenPty =
					windowsClickable && dev.online && dev.mode !== 'local_only' && !dev.session_locked}
				{#if canOpenPty}
					<button
						type="button"
						title={dev.os_info || `${dev.name} (PowerShell)`}
						on:click={() => {
							onCreate({
								mode: 'windows',
								accountId: dev.device_id,
								name: dev.name,
								target: `${dev.name} (PowerShell)`
							});
							onCloseMenu?.();
						}}
					>
						<span class="size-1.5 shrink-0 rounded-full bg-emerald-500"></span>
						<span class="flex-1 truncate text-start">{dev.name}</span>
						<span
							class="ms-auto shrink-0 rounded px-1 py-0.5 text-[10px] font-medium bg-teal-500/15 text-teal-700 dark:text-teal-300 border border-teal-500/25"
						>
							PowerShell
						</span>
					</button>
				{:else}
					{@const reason = !dev.online
						? $i18n.t('echo.terminal.pty_reason_offline')
						: dev.session_locked
							? $i18n.t('echo.terminal.pty_reason_locked')
							: dev.mode === 'local_only'
								? $i18n.t('echo.terminal.pty_reason_local_only')
								: 'PowerShell'}
					<button
						type="button"
						disabled
						aria-disabled="true"
						title={!windowsClickable &&
						dev.online &&
						dev.mode !== 'local_only' &&
						!dev.session_locked
							? disabledReason
							: dev.os_info || dev.name}
						class="opacity-50 cursor-not-allowed text-gray-400 dark:text-gray-500"
					>
						<span
							class="size-1.5 shrink-0 rounded-full {dev.online ? 'bg-amber-500' : 'bg-gray-400'}"
						></span>
						<span class="flex-1 truncate text-start">{dev.name}</span>
						<span
							class="ms-auto shrink-0 text-[10px] text-gray-400 dark:text-gray-500 truncate max-w-28"
						>
							{reason}
						</span>
					</button>
				{/if}
			{/each}
		{:else}
			<button
				type="button"
				disabled
				class="opacity-50 cursor-not-allowed text-gray-400 dark:text-gray-500"
			>
				<span class="flex-1 text-start truncate">{$i18n.t('echo.desktop.no_devices_short')}</span>
			</button>
		{/if}
		{#if onConfigureDesktops}
			<hr />
			<button
				type="button"
				on:click={() => {
					onConfigureDesktops?.();
					onCloseMenu?.();
				}}
			>
				<EchoIcon name="settings" size={14} />
				<span class="flex-1 text-start truncate">{$i18n.t('echo.desktop.manage_devices')}</span>
			</button>
		{/if}
	</EchoDropdownSub>
{/if}
