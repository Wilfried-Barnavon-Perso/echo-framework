<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 -->
<script lang="ts">
	import { onDestroy, onMount, getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';
	import { goto } from '$app/navigation';
	import { toast } from 'svelte-sonner';
	import ConfirmDialog from '$lib/components/common/ConfirmDialog.svelte';
	import Spinner from '$lib/components/common/Spinner.svelte';
	import UserSettingField from '$lib/components/chat/Settings/UserSettingField.svelte';
	import UserSettingSection from '$lib/components/chat/Settings/UserSettingSection.svelte';
	import { chatId, workspaceCounts } from '$lib/stores';
	import {
		echoDesktopDevices,
		echoTabOpenRequest,
		refreshEchoDesktopDevices
	} from '$lib/stores/echo';
	import {
		ECHO_DESKTOP_MODE_OPTIONS,
		createEchoDesktopDevice,
		downloadEchoDesktopBundle,
		downloadEchoDesktopInstaller,
		formatEchoDesktopEncoderLabel,
		getEchoDesktopClientInfo,
		rePairEchoDesktopDevice,
		revokeEchoDesktopDevice,
		setEchoDesktopMode,
		triggerEchoBlobDownload,
		type EchoDesktopClientInfo,
		type EchoDesktopDevice,
		type EchoDesktopMode,
		type EchoDesktopPairingResult
	} from '$lib/apis/echo/desktop';

	const i18n: Writable<i18nType> = getContext('i18n');

	const inputClass =
		'h-7 w-full rounded-lg border border-gray-100/50 bg-gray-50/40 px-2 text-xs text-gray-700 outline-hidden transition-colors placeholder:text-gray-300 focus:border-blue-400 dark:border-white/[0.04] dark:bg-white/[0.03] dark:text-gray-300 dark:placeholder:text-gray-700 dark:focus:border-blue-500';
	const primaryBtnClass =
		'flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-gray-900 px-2.5 text-xs font-normal text-white transition hover:bg-black disabled:opacity-50 dark:bg-gray-100 dark:text-gray-900 dark:hover:bg-white';
	const secondaryBtnClass =
		'flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg border border-gray-200 bg-white px-2.5 text-xs font-normal text-gray-700 transition hover:bg-gray-50 disabled:opacity-50 dark:border-white/[0.08] dark:bg-white/[0.03] dark:text-gray-300 dark:hover:bg-white/[0.06]';
	const dangerBtnClass =
		'flex h-7 shrink-0 items-center justify-center gap-1.5 rounded-lg bg-red-600 px-2.5 text-xs font-normal text-white transition hover:bg-red-700 disabled:opacity-50 dark:bg-red-500/90 dark:hover:bg-red-500';

	let loading = true;
	let refreshingDevices = false;
	let clientInfo: EchoDesktopClientInfo | null = null;
	let bundleDeviceName = '';
	let pairDeviceName = '';
	let downloadingBundle = false;
	let downloadingExe = false;
	let generatingPair = false;
	let busyDeviceIds: Record<string, boolean> = {};
	let activePairing: EchoDesktopPairingResult | null = null;
	let remainingSec = 0;
	let countdownTimer: ReturnType<typeof setInterval> | null = null;

	let confirmRevokeOpen = false;
	let revokeTarget: EchoDesktopDevice | null = null;

	const formatMmSs = (totalSec: number): string => {
		const s = Math.max(0, Math.floor(totalSec));
		const mins = Math.floor(s / 60);
		const secs = s % 60;
		return `${String(mins).padStart(2, '0')}:${String(secs).padStart(2, '0')}`;
	};

	const computeRemainingSec = (pairing: EchoDesktopPairingResult | null): number => {
		if (!pairing) return 0;
		const expiresMs =
			pairing.expires_at > 1e12 ? pairing.expires_at : pairing.expires_at * 1000;
		return Math.max(0, Math.floor((expiresMs - Date.now()) / 1000));
	};

	const stopCountdown = () => {
		if (countdownTimer !== null) {
			clearInterval(countdownTimer);
			countdownTimer = null;
		}
	};

	const startCountdown = (pairing: EchoDesktopPairingResult | null) => {
		stopCountdown();
		remainingSec = computeRemainingSec(pairing);
		if (pairing && remainingSec > 0) {
			countdownTimer = setInterval(() => {
				remainingSec = computeRemainingSec(activePairing);
				if (remainingSec <= 0) {
					stopCountdown();
				}
			}, 1000);
		}
	};

	$: if (activePairing) {
		startCountdown(activePairing);
	} else {
		stopCountdown();
		remainingSec = 0;
	}

	$: if (!loading) {
		workspaceCounts.update((counts) => ({
			...counts,
			desktop: $echoDesktopDevices.length
		}));
	}

	const copyToClipboard = async (value: string | null | undefined, successKey: string) => {
		if (!value) return;
		try {
			await navigator.clipboard.writeText(value);
			toast.success($i18n.t(successKey));
		} catch (reason) {
			toast.error(
				reason instanceof Error ? reason.message : $i18n.t('echo.api.default_error')
			);
		}
	};

	const loadClientInfo = async () => {
		try {
			clientInfo = await getEchoDesktopClientInfo();
		} catch {
			clientInfo = {
				available: false,
				version: null,
				filename: null,
				size_bytes: null,
				sha256: null,
				updated_at: null,
				platform: null
			};
		}
	};

	const handleDownloadBundle = async () => {
		if (!clientInfo?.available || downloadingBundle) return;
		downloadingBundle = true;
		try {
			const blob = await downloadEchoDesktopBundle({
				name: bundleDeviceName.trim() || $i18n.t('echo.desktop.default_device_name')
			});
			triggerEchoBlobDownload(blob, 'EchoDesktopAgent-Bundle.zip');
			await refreshEchoDesktopDevices(true);
			toast.success($i18n.t('echo.desktop.bundle_downloaded'));
		} catch (reason) {
			toast.error(
				reason instanceof Error ? reason.message : $i18n.t('echo.api.default_error')
			);
		} finally {
			downloadingBundle = false;
		}
	};

	const handleDownloadInstaller = async () => {
		if (!clientInfo?.available || downloadingExe) return;
		downloadingExe = true;
		try {
			const blob = await downloadEchoDesktopInstaller();
			triggerEchoBlobDownload(
				blob,
				clientInfo?.filename || 'EchoDesktopAgent-Setup.exe'
			);
			toast.success($i18n.t('echo.desktop.installer_downloaded'));
		} catch (reason) {
			toast.error(
				reason instanceof Error ? reason.message : $i18n.t('echo.api.default_error')
			);
		} finally {
			downloadingExe = false;
		}
	};

	const handleCopySha256 = () =>
		copyToClipboard(clientInfo?.sha256, 'echo.desktop.sha256_copied');

	const handleGeneratePairing = async () => {
		if (generatingPair) return;
		generatingPair = true;
		try {
			activePairing = await createEchoDesktopDevice(
				pairDeviceName.trim() || $i18n.t('echo.desktop.default_device_name')
			);
			await refreshEchoDesktopDevices(true);
		} catch (reason) {
			toast.error(
				reason instanceof Error ? reason.message : $i18n.t('echo.api.default_error')
			);
		} finally {
			generatingPair = false;
		}
	};

	const handleCopyPairingCode = () =>
		copyToClipboard(activePairing?.pairing_code, 'echo.desktop.code_copied');

	const handleRefreshDevices = async () => {
		if (refreshingDevices) return;
		refreshingDevices = true;
		try {
			await refreshEchoDesktopDevices(true);
		} finally {
			refreshingDevices = false;
		}
	};

	const handleChangeMode = async (dev: EchoDesktopDevice, mode: EchoDesktopMode) => {
		if (busyDeviceIds[dev.device_id]) return;
		busyDeviceIds = { ...busyDeviceIds, [dev.device_id]: true };
		try {
			const updated = await setEchoDesktopMode(dev.device_id, mode);
			echoDesktopDevices.update((list) =>
				list.map((item) => (item.device_id === updated.device_id ? updated : item))
			);
		} catch (reason) {
			toast.error(
				reason instanceof Error ? reason.message : $i18n.t('echo.api.default_error')
			);
		} finally {
			busyDeviceIds = { ...busyDeviceIds, [dev.device_id]: false };
		}
	};

	const handleRePair = async (dev: EchoDesktopDevice) => {
		if (busyDeviceIds[dev.device_id]) return;
		busyDeviceIds = { ...busyDeviceIds, [dev.device_id]: true };
		try {
			activePairing = await rePairEchoDesktopDevice(dev.device_id);
		} catch (reason) {
			toast.error(
				reason instanceof Error ? reason.message : $i18n.t('echo.api.default_error')
			);
		} finally {
			busyDeviceIds = { ...busyDeviceIds, [dev.device_id]: false };
		}
	};

	const handleOpenTab = async (dev: EchoDesktopDevice) => {
		const targetChatId = $chatId || '';
		echoTabOpenRequest.set({
			chatId: targetChatId,
			kind: 'echo-desktop',
			payload: { deviceId: dev.device_id, name: dev.name }
		});
		await goto(targetChatId ? `/c/${targetChatId}` : '/');
	};

	const requestRevoke = (dev: EchoDesktopDevice) => {
		revokeTarget = dev;
		confirmRevokeOpen = true;
	};

	const confirmRevoke = async () => {
		const target = revokeTarget;
		if (!target) return;
		busyDeviceIds = { ...busyDeviceIds, [target.device_id]: true };
		try {
			await revokeEchoDesktopDevice(target.device_id);
			echoDesktopDevices.update((list) =>
				list.filter((item) => item.device_id !== target.device_id)
			);
			if (activePairing?.device_id === target.device_id) {
				activePairing = null;
			}
			toast.success($i18n.t('echo.desktop.revoked_success'));
		} catch (reason) {
			toast.error(
				reason instanceof Error ? reason.message : $i18n.t('echo.api.default_error')
			);
		} finally {
			busyDeviceIds = { ...busyDeviceIds, [target.device_id]: false };
			revokeTarget = null;
		}
	};

	onMount(async () => {
		try {
			await Promise.allSettled([loadClientInfo(), refreshEchoDesktopDevices(true)]);
		} finally {
			loading = false;
		}
	});

	onDestroy(() => {
		stopCountdown();
	});
</script>

<div id="workspace-desktop" class="mx-auto flex w-full max-w-5xl flex-col py-3 pb-8 text-sm">
	<div class="mb-3 flex shrink-0 items-start justify-between gap-3">
		<div>
			<div class="text-sm font-semibold text-gray-900 dark:text-gray-100">
				{$i18n.t('echo.desktop.settings_title')}
			</div>
			<p class="mt-0.5 text-xs text-gray-500 dark:text-gray-400">
				{$i18n.t('echo.desktop.settings_subtitle')}
			</p>
		</div>
	</div>

	<div class="w-full">
		{#if loading}
			<div class="flex h-40 items-center justify-center">
				<Spinner className="size-5" />
			</div>
		{:else}
			<UserSettingSection first title={$i18n.t('echo.desktop.section_download')}>
				<div
					class="flex flex-col gap-2.5 rounded-xl border border-gray-100/70 bg-gray-50/40 p-3 dark:border-white/[0.06] dark:bg-white/[0.02]"
				>
					<p class="text-xs text-gray-500 dark:text-gray-400">
						{$i18n.t('echo.desktop.section_download_desc')}
					</p>

					<UserSettingField
						forId="echo-desktop-bundle-name"
						label={$i18n.t('echo.desktop.device_name_label')}
					>
						<input
							id="echo-desktop-bundle-name"
							type="text"
							bind:value={bundleDeviceName}
							placeholder={$i18n.t('echo.desktop.device_name_placeholder')}
							class={inputClass}
						/>
					</UserSettingField>

					<div class="flex flex-wrap items-center gap-2">
						<button
							type="button"
							disabled={!clientInfo?.available || downloadingBundle}
							on:click={handleDownloadBundle}
							class={primaryBtnClass}
						>
							{#if downloadingBundle}
								<Spinner className="size-3.5" />
							{/if}
							<span>{$i18n.t('echo.desktop.download_bundle_btn')}</span>
						</button>

						<button
							type="button"
							disabled={!clientInfo?.available || downloadingExe}
							on:click={handleDownloadInstaller}
							class={secondaryBtnClass}
						>
							{#if downloadingExe}
								<Spinner className="size-3.5" />
							{/if}
							<span>{$i18n.t('echo.desktop.download_installer_btn')}</span>
						</button>
					</div>

					{#if clientInfo && !clientInfo.available}
						<div
							class="rounded-lg border border-amber-500/25 bg-amber-500/10 px-2.5 py-2 text-xs text-amber-800 dark:text-amber-200"
						>
							<div class="font-medium">
								{$i18n.t('echo.desktop.installer_unavailable_title')}
							</div>
							<div class="mt-0.5 text-[11px] opacity-90">
								{$i18n.t('echo.desktop.installer_unavailable_desc')}
							</div>
						</div>
					{:else if clientInfo?.available}
						<div
							class="flex flex-wrap items-center justify-between gap-2 text-[11px] text-gray-500 dark:text-gray-400"
						>
							<span>
								{$i18n.t('echo.desktop.installer_meta', {
									version: clientInfo.version || '—',
									size: ((clientInfo.size_bytes || 0) / (1024 * 1024)).toFixed(1)
								})}
							</span>
							{#if clientInfo.sha256}
								<div class="flex items-center gap-1.5">
									<span class="font-mono text-[10px]">
										{clientInfo.sha256.slice(0, 16)}…
									</span>
									<button
										type="button"
										on:click={handleCopySha256}
										class="rounded px-1.5 py-0.5 text-[10px] font-medium bg-gray-200/70 text-gray-700 hover:bg-gray-300/70 dark:bg-white/[0.06] dark:text-gray-300 dark:hover:bg-white/[0.1]"
									>
										{$i18n.t('echo.desktop.copy_sha256')}
									</button>
								</div>
							{/if}
						</div>
					{/if}
				</div>
			</UserSettingSection>

			<UserSettingSection title={$i18n.t('echo.desktop.section_pair')}>
				<div
					class="flex flex-col gap-2.5 rounded-xl border border-gray-100/70 bg-gray-50/40 p-3 dark:border-white/[0.06] dark:bg-white/[0.02]"
				>
					<p class="text-xs text-gray-500 dark:text-gray-400">
						{$i18n.t('echo.desktop.section_pair_desc')}
					</p>

					<div class="flex flex-col gap-2 sm:flex-row sm:items-end">
						<div class="flex-1">
							<UserSettingField
								forId="echo-desktop-pair-name"
								label={$i18n.t('echo.desktop.device_name_label')}
							>
								<input
									id="echo-desktop-pair-name"
									type="text"
									bind:value={pairDeviceName}
									placeholder={$i18n.t('echo.desktop.device_name_placeholder')}
									class={inputClass}
								/>
							</UserSettingField>
						</div>
						<button
							type="button"
							disabled={generatingPair}
							on:click={handleGeneratePairing}
							class={primaryBtnClass}
						>
							{#if generatingPair}
								<Spinner className="size-3.5" />
							{/if}
							<span>{$i18n.t('echo.desktop.generate_pair_btn')}</span>
						</button>
					</div>

					{#if activePairing}
						<div
							class="flex flex-col gap-2 rounded-lg border border-blue-500/25 bg-blue-500/5 p-3 dark:border-blue-400/25 dark:bg-blue-500/10"
						>
							<div class="flex flex-wrap items-center justify-between gap-2">
								<div class="text-xs font-semibold text-blue-900 dark:text-blue-100">
									{$i18n.t('echo.desktop.pair_card_title', {
										name: activePairing.name
									})}
								</div>
								<span
									class="rounded-full px-2 py-0.5 text-[11px] font-medium {remainingSec > 0
										? 'bg-blue-500/15 text-blue-700 dark:text-blue-300'
										: 'bg-red-500/15 text-red-700 dark:text-red-300'}"
								>
									{remainingSec > 0
										? $i18n.t('echo.desktop.pair_expires_in', {
												time: formatMmSs(remainingSec)
											})
										: $i18n.t('echo.desktop.pair_expired')}
								</span>
							</div>

							<div class="flex flex-wrap items-center gap-2">
								<a
									href={activePairing.pair_uri}
									class="inline-flex h-7 items-center justify-center rounded-lg bg-blue-600 px-2.5 text-xs font-medium text-white transition hover:bg-blue-700"
								>
									{$i18n.t('echo.desktop.pair_open_uri_btn')}
								</a>
								<button
									type="button"
									on:click={() =>
										copyToClipboard(
											activePairing?.pair_uri,
											'echo.desktop.pair_uri_copied'
										)}
									class={secondaryBtnClass}
								>
									{$i18n.t('echo.desktop.pair_copy_uri')}
								</button>
							</div>

							<div class="flex flex-col gap-1">
								<span class="text-[11px] text-blue-800/80 dark:text-blue-200/80">
									{$i18n.t('echo.desktop.pair_url_label')}
								</span>
								<div class="flex items-center gap-2">
									<code
										class="flex-1 select-all truncate rounded-md border border-blue-500/20 bg-white/80 px-2 py-1 font-mono text-xs text-blue-950 dark:bg-black/30 dark:text-blue-100"
									>
										{activePairing.exchange_url}
									</code>
									<button
										type="button"
										on:click={() =>
											copyToClipboard(
												activePairing?.exchange_url,
												'echo.desktop.pair_url_copied'
											)}
										class={secondaryBtnClass}
									>
										{$i18n.t('echo.desktop.copy_url_btn')}
									</button>
								</div>
							</div>

							<div class="flex flex-col gap-1">
								<span class="text-[11px] text-blue-800/80 dark:text-blue-200/80">
									{$i18n.t('echo.desktop.pair_code_label')}
								</span>
								<div class="flex items-center gap-2">
									<code
										class="flex-1 select-all truncate rounded-md border border-blue-500/20 bg-white/80 px-2 py-1 font-mono text-xs text-blue-950 dark:bg-black/30 dark:text-blue-100"
									>
										{activePairing.pairing_code}
									</code>
									<button
										type="button"
										on:click={handleCopyPairingCode}
										class={secondaryBtnClass}
									>
										{$i18n.t('echo.desktop.copy_code_btn')}
									</button>
								</div>
							</div>

							<p class="text-[11px] text-blue-800/75 dark:text-blue-200/75">
								{$i18n.t('echo.desktop.pair_security_note')}
							</p>
						</div>
					{/if}
				</div>
			</UserSettingSection>

			<UserSettingSection title={$i18n.t('echo.desktop.section_devices')}>
				<div
					class="flex flex-col gap-2.5 rounded-xl border border-gray-100/70 bg-gray-50/40 p-3 dark:border-white/[0.06] dark:bg-white/[0.02]"
				>
					<div class="flex flex-wrap items-center justify-between gap-2">
						<p class="text-xs text-gray-500 dark:text-gray-400">
							{$i18n.t('echo.desktop.section_devices_desc')}
						</p>
						<button
							type="button"
							disabled={refreshingDevices}
							on:click={handleRefreshDevices}
							class={secondaryBtnClass}
						>
							{#if refreshingDevices}
								<Spinner className="size-3.5" />
							{/if}
							<span>{$i18n.t('echo.desktop.refresh_btn')}</span>
						</button>
					</div>

					{#if $echoDesktopDevices.length === 0}
						<div
							class="rounded-lg border border-dashed border-gray-200 py-5 text-center text-xs text-gray-500 dark:border-white/[0.08] dark:text-gray-400"
						>
							{$i18n.t('echo.desktop.no_devices')}
						</div>
					{:else}
						<div class="flex flex-col gap-2">
							{#each $echoDesktopDevices as dev (dev.device_id)}
								{@const busy = Boolean(busyDeviceIds[dev.device_id])}
								<div
									class="flex flex-col gap-2 rounded-lg border border-gray-200/70 bg-white/70 p-2.5 dark:border-white/[0.06] dark:bg-black/20"
								>
									<div class="flex flex-wrap items-center justify-between gap-2">
										<div class="min-w-0 flex items-center gap-2">
											<span
												class="truncate text-xs font-semibold text-gray-900 dark:text-gray-100"
											>
												{dev.name}
											</span>
											<span
												class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium {dev.online
													? 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
													: !dev.paired
														? 'bg-blue-500/10 text-blue-700 dark:text-blue-300'
														: 'bg-gray-200/70 text-gray-600 dark:bg-white/[0.06] dark:text-gray-400'}"
											>
												<span
													class="size-1.5 rounded-full {dev.online
														? 'bg-emerald-500'
														: !dev.paired
															? 'bg-blue-500'
															: 'bg-gray-400'}"
												></span>
												{dev.online
													? $i18n.t('echo.desktop.status_online')
													: !dev.paired
														? $i18n.t('echo.desktop.status_pending')
														: $i18n.t('echo.desktop.status_offline')}
											</span>
										</div>

										{#if dev.online}
											<div
												class="inline-flex items-center rounded-md border border-gray-200 bg-gray-100/70 p-0.5 dark:border-white/[0.08] dark:bg-white/[0.03]"
												role="group"
											>
												{#each ECHO_DESKTOP_MODE_OPTIONS as modeItem (modeItem.id)}
													{@const selected = dev.mode === modeItem.id}
													<button
														type="button"
														disabled={!dev.online || busy}
														title={$i18n.t(modeItem.tooltipKey)}
														aria-label={`${modeItem.label} — ${$i18n.t(modeItem.tooltipKey)}`}
														aria-pressed={selected}
														on:click={() => handleChangeMode(dev, modeItem.id)}
														class="rounded px-2 py-0.5 text-[11px] font-medium transition disabled:opacity-45 {selected
															? modeItem.id === 'agent_control'
																? 'bg-red-500/15 text-red-700 dark:text-red-300'
																: modeItem.id === 'user_control'
																	? 'bg-blue-500/15 text-blue-700 dark:text-blue-300'
																	: modeItem.id === 'agent_view'
																		? 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
																		: modeItem.id === 'user_view'
																			? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
																			: modeItem.id === 'remote_console'
																				? 'bg-teal-500/15 text-teal-700 dark:text-teal-300'
																				: 'bg-white text-gray-900 shadow-xs dark:bg-gray-700 dark:text-white'
															: 'text-gray-600 hover:text-gray-900 dark:text-gray-400 dark:hover:text-gray-200'}"
													>
														{modeItem.label}
													</button>
												{/each}
											</div>
										{/if}
									</div>

									<div
										class="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px] text-gray-500 dark:text-gray-400"
									>
										{#if dev.os_info}
											<span class="font-mono">{dev.os_info}</span>
										{/if}
										{#if dev.online}
											{#if dev.agent_version}
												<span class="font-mono">
													{$i18n.t('echo.desktop.agent_version_label', {
														version: dev.agent_version
													})}
												</span>
												{#if clientInfo?.version && dev.agent_version !== clientInfo.version}
													<span
														class="rounded px-1.5 py-0.5 text-[10px] font-medium bg-amber-500/15 text-amber-700 dark:text-amber-300"
													>
														{$i18n.t('echo.desktop.agent_update_badge', {
															version: clientInfo.version
														})}
													</span>
												{/if}
											{/if}
											<span>
												{$i18n.t('echo.desktop.monitors_count', {
													count: dev.monitors?.length || 1
												})}
											</span>
											<span
												title={dev.encoders?.length ? dev.encoders.join(', ') : undefined}
											>
												{$i18n.t('echo.desktop.encoder_label', {
													encoder:
														formatEchoDesktopEncoderLabel(dev.active_encoder) || 'auto'
												})}
											</span>
										{/if}
									</div>

									<div class="flex flex-wrap items-center gap-1.5 pt-0.5">
										<button
											type="button"
											on:click={() => handleOpenTab(dev)}
											class={secondaryBtnClass}
										>
											{$i18n.t('echo.desktop.open_tab_btn')}
										</button>
										<button
											type="button"
											disabled={busy}
											on:click={() => handleRePair(dev)}
											class={secondaryBtnClass}
										>
											{$i18n.t('echo.desktop.re_pair_btn')}
										</button>
										<button
											type="button"
											disabled={busy}
											on:click={() => requestRevoke(dev)}
											class={dangerBtnClass}
										>
											{$i18n.t('echo.desktop.revoke_btn')}
										</button>
									</div>
								</div>
							{/each}
						</div>
					{/if}
				</div>
			</UserSettingSection>
		{/if}
	</div>
</div>

<ConfirmDialog
	bind:show={confirmRevokeOpen}
	title={$i18n.t('echo.desktop.revoke_confirm_title')}
	message={$i18n.t('echo.desktop.revoke_confirm_msg', {
		name: revokeTarget?.name || ''
	})}
	confirmLabel={$i18n.t('echo.desktop.revoke_btn')}
	on:confirm={confirmRevoke}
/>
