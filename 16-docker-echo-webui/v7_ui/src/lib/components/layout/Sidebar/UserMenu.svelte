<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, type Snippet } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { getSessionUser, userSignOut } from '$lib/apis/auths';
	import { SOVEREIGN_THEMES, WEBUI_API_BASE_URL } from '$lib/constants';
	import { theme, user } from '$lib/stores';
	import { setTheme } from '$lib/utils/theme';
	import { safeImageUrl } from '$lib/utils/safeImageUrl';
	import type { SovereignTheme } from '$lib/types';
	import Icon from '$lib/components/icons/Icon.svelte';
	import UserStatusModal from './UserStatusModal.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let {
		show = $bindable(false),
		onOpenSettings,
		children
	}: {
		show?: boolean;
		onOpenSettings?: () => void;
		children?: Snippet;
	} = $props();

	let statusModalOpen = $state(false);

	const themeIcon = (value: SovereignTheme): 'monitor' | 'sun' | 'moon' => {
		if (value === 'light') return 'sun';
		if (value === 'system') return 'monitor';
		return 'moon';
	};

	const themeLabelKey = (value: SovereignTheme): string => {
		switch (value) {
			case 'light':
				return 'echo.shell.user_menu.theme_light';
			case 'dark':
				return 'echo.shell.user_menu.theme_dark';
			case 'oled-dark':
				return 'echo.shell.user_menu.theme_oled';
			default:
				return 'echo.shell.user_menu.theme_system';
		}
	};

	const purgeServiceWorkerCaches = async (): Promise<void> => {
		if (typeof navigator === 'undefined' || !navigator.serviceWorker) return;
		const controller = navigator.serviceWorker.controller;
		if (controller) {
			controller.postMessage({ type: 'PURGE_CACHES' });
		}
		try {
			const reg = await navigator.serviceWorker.ready;
			reg.active?.postMessage({ type: 'PURGE_CACHES' });
		} catch {
			// Ignorer si aucun Service Worker actif.
		}
	};

	const signOut = async () => {
		show = false;
		await purgeServiceWorkerCaches();
		try {
			await userSignOut();
		} finally {
			if (typeof localStorage !== 'undefined') {
				localStorage.removeItem('token');
			}
			location.href = '/auth';
		}
	};

	const avatarUrl = $derived(
		$user?.profile_image_url?.startsWith('data:')
			? $user.profile_image_url
			: $user?.id
				? `${WEBUI_API_BASE_URL}/users/${encodeURIComponent($user.id)}/profile/image`
				: '/user.png'
	);
</script>

<UserStatusModal
	bind:show={statusModalOpen}
	onSave={async () => {
		const token = typeof localStorage !== 'undefined' ? (localStorage.getItem('token') ?? '') : '';
		try {
			user.set(await getSessionUser(token));
		} catch {
			// Ignore transient refresh failure.
		}
	}}
/>

<svelte:window
	onkeydown={(e) => {
		if (e.key === 'Escape' && show) {
			show = false;
		}
	}}
/>

<div class="relative">
	<button
		type="button"
		aria-haspopup="menu"
		aria-expanded={show}
		onclick={() => (show = !show)}
		class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs hover:bg-gray-100 dark:hover:bg-gray-800"
	>
		{#if children}
			{@render children()}
		{:else}
			<img
				src={safeImageUrl(avatarUrl)}
				alt=""
				class="size-6 shrink-0 rounded-full object-cover"
			/>
			<span class="min-w-0 flex-1 truncate font-medium text-gray-800 dark:text-gray-100">
				{$user?.name || $user?.email || $i18n.t('echo.shell.user_menu.account')}
			</span>
		{/if}
	</button>

	{#if show}
		<div
			role="menu"
			class="absolute bottom-full left-0 z-50 mb-1 w-60 rounded-xl border border-gray-200 bg-white p-1.5 text-xs shadow-xl dark:border-gray-700 dark:bg-gray-900"
		>
			<div class="px-2 py-1.5">
				<div class="truncate font-semibold text-gray-900 dark:text-gray-100">
					{$user?.name || $user?.email}
				</div>
				{#if $user?.email}
					<div class="truncate text-[0.7rem] text-gray-500">{$user.email}</div>
				{/if}
			</div>

			<hr class="my-1 border-gray-200 dark:border-gray-800" />

			<button
				type="button"
				role="menuitem"
				onclick={() => {
					show = false;
					statusModalOpen = true;
				}}
				class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800"
			>
				<Icon name="sparkles" className="size-3.5" />
				<span>{$i18n.t('echo.shell.user_menu.update_status')}</span>
			</button>

			<button
				type="button"
				role="menuitem"
				onclick={() => {
					show = false;
					onOpenSettings?.();
				}}
				class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-gray-100 dark:hover:bg-gray-800"
			>
				<Icon name="settings" className="size-3.5" />
				<span>{$i18n.t('echo.shell.user_menu.settings')}</span>
			</button>

			{#if $user?.role === 'admin'}
				<a
					href="/admin"
					role="menuitem"
					onclick={() => (show = false)}
					class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 hover:bg-gray-100 dark:hover:bg-gray-800"
				>
					<Icon name="user" className="size-3.5" />
					<span>{$i18n.t('echo.shell.user_menu.admin_panel')}</span>
				</a>
			{/if}

			<hr class="my-1 border-gray-200 dark:border-gray-800" />

			<div class="px-2 py-1">
				<div class="mb-1 text-[0.65rem] font-semibold uppercase tracking-wide text-gray-500">
					{$i18n.t('echo.shell.user_menu.theme_label')}
				</div>
				<div class="grid grid-cols-2 gap-1">
					{#each SOVEREIGN_THEMES as option (option)}
						<button
							type="button"
							onclick={() => setTheme(option)}
							class="flex items-center gap-1.5 rounded-md border px-2 py-1 text-[0.7rem] transition {$theme === option
								? 'border-gray-900 bg-gray-900 text-white dark:border-white dark:bg-white dark:text-gray-900'
								: 'border-gray-200 text-gray-700 hover:bg-gray-100 dark:border-gray-700 dark:text-gray-300 dark:hover:bg-gray-800'}"
						>
							<Icon name={themeIcon(option)} className="size-3" />
							<span class="truncate">{$i18n.t(themeLabelKey(option))}</span>
						</button>
					{/each}
				</div>
			</div>

			<hr class="my-1 border-gray-200 dark:border-gray-800" />

			<button
				type="button"
				role="menuitem"
				onclick={() => void signOut()}
				class="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-red-600 hover:bg-red-50 dark:text-red-400 dark:hover:bg-red-950/40"
			>
				<Icon name="logout" className="size-3.5" />
				<span>{$i18n.t('echo.shell.user_menu.sign_out')}</span>
			</button>
		</div>
	{/if}
</div>
