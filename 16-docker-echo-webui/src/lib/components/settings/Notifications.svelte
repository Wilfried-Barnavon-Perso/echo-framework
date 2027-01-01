<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { toast } from 'svelte-sonner';
	import { settings } from '$lib/stores';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		saveSettings
	}: {
		saveSettings?: (patch: Record<string, unknown>) => Promise<void> | void;
	} = $props();

	const SOUND_STYLES = ['hey', 'chime', 'soft', 'bell', 'tap'] as const;
	type SoundStyle = (typeof SOUND_STYLES)[number];

	let browserEnabled = $state(false);
	let soundEnabled = $state(true);
	let soundStyle = $state<SoundStyle>('hey');

	$effect(() => {
		browserEnabled = Boolean($settings?.notificationEnabled);
		soundEnabled = $settings?.notificationSound !== false;
		const savedStyle = String($settings?.notificationSoundStyle ?? 'hey');
		soundStyle = (SOUND_STYLES as readonly string[]).includes(savedStyle)
			? (savedStyle as SoundStyle)
			: 'hey';
	});

	async function toggleBrowserNotifications(next: boolean) {
		if (next && typeof Notification !== 'undefined' && Notification.permission === 'default') {
			const perm = await Notification.requestPermission();
			if (perm !== 'granted') {
				browserEnabled = false;
				toast.warning(
					$i18n.t('echo.settings.notif_permission_denied', {
						defaultValue: 'Autorisation de notification refusée par le navigateur.'
					})
				);
				return;
			}
		}
		browserEnabled = next;
		await saveSettings?.({ notificationEnabled: next });
	}

	async function toggleSound(next: boolean) {
		soundEnabled = next;
		await saveSettings?.({ notificationSound: next });
	}

	async function selectStyle(next: string) {
		soundStyle = next as SoundStyle;
		await saveSettings?.({ notificationSoundStyle: soundStyle });
	}
</script>

<div class="space-y-4 text-xs text-gray-800 dark:text-gray-200">
	<h3 class="text-sm font-semibold text-gray-900 dark:text-gray-100">
		{$i18n.t('echo.settings.tab_notifications', { defaultValue: 'Notifications' })}
	</h3>

	<div class="space-y-3 rounded-xl border border-gray-200/80 p-3.5 dark:border-gray-800">
		<label for="settings-notif-browser" class="flex cursor-pointer items-center justify-between gap-3">
			<div>
				<div class="font-medium">
					{$i18n.t('echo.settings.notif_browser', { defaultValue: 'Notifications du navigateur' })}
				</div>
				<div class="text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.settings.notif_browser_desc', {
						defaultValue: 'Alerter lorsque l’onglet ECHO est en arrière-plan.'
					})}
				</div>
			</div>
			<input
				id="settings-notif-browser"
				name="notificationEnabled"
				type="checkbox"
				checked={browserEnabled}
				onchange={(e) => void toggleBrowserNotifications((e.currentTarget as HTMLInputElement).checked)}
				class="size-4 accent-gray-900 dark:accent-white"
			/>
		</label>

		<label for="settings-notif-sound" class="flex cursor-pointer items-center justify-between gap-3">
			<div class="font-medium">
				{$i18n.t('echo.settings.notif_sound', { defaultValue: 'Signal sonore' })}
			</div>
			<input
				id="settings-notif-sound"
				name="notificationSound"
				type="checkbox"
				checked={soundEnabled}
				onchange={(e) => void toggleSound((e.currentTarget as HTMLInputElement).checked)}
				class="size-4 accent-gray-900 dark:accent-white"
			/>
		</label>

		<div class="flex flex-col gap-1.5 sm:flex-row sm:items-center sm:justify-between">
			<label for="settings-notif-style" class="font-medium">
				{$i18n.t('echo.settings.notif_sound_style', { defaultValue: 'Style sonore' })}
			</label>
			<select
				id="settings-notif-style"
				name="notificationSoundStyle"
				value={soundStyle}
				disabled={!soundEnabled}
				onchange={(e) => void selectStyle((e.currentTarget as HTMLSelectElement).value)}
				class="w-full rounded-lg border border-gray-200 bg-white px-2.5 py-1.5 text-xs outline-none disabled:opacity-50 sm:w-44 dark:border-gray-700 dark:bg-gray-800"
			>
				{#each SOUND_STYLES as style (style)}
					<option value={style}>
						{$i18n.t(`echo.settings.sound_style_${style}`, { defaultValue: style })}
					</option>
				{/each}
			</select>
		</div>
	</div>
</div>
