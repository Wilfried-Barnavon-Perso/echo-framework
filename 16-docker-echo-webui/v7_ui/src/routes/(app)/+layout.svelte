<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onDestroy, onMount, type Snippet } from 'svelte';
	import { get, type Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import { SHELL_LIMITS } from '$lib/constants';
	import { banners, chatId, config, mobile, models, settings, tools, user } from '$lib/stores';
	import { checkHealthHead, getBackendConfig, getModels, getTools } from '$lib/apis';
	import { getSessionUser } from '$lib/apis/auths';
	import { getBanners } from '$lib/apis/configs';
	import { getUserSettings } from '$lib/apis/users';
	import {
		refreshEchoChannels,
		refreshEchoLlmCatalog,
		requestEchoTabOpen,
		startEchoWmStream,
		subscribeEchoWmEvents,
		type EchoTabKind
	} from '$lib/stores/echo';
	import { setAppFontFamily, setHighContrastMode, setTextScale } from '$lib/utils/text-scale';
	import BannerComponent from '$lib/components/common/Banner.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let { children }: { children: Snippet } = $props();

	let keepAliveTimer: ReturnType<typeof setInterval> | null = null;
	let stopWm: (() => void) | null = null;
	let unsubscribeWm: (() => void) | null = null;
	let mediaCleanup: (() => void) | null = null;

	const isPending = $derived($user?.role === 'pending');

	async function hydrateWorkspaceData(token: string) {
		const [nextBanners, nextTools, nextSettings, nextModels] = await Promise.allSettled([
			getBanners(token),
			getTools(token),
			getUserSettings(token),
			getModels(token)
		]);
		if (nextBanners.status === 'fulfilled') banners.set(nextBanners.value);
		if (nextTools.status === 'fulfilled') tools.set(nextTools.value);
		if (nextSettings.status === 'fulfilled' && nextSettings.value) {
			settings.set(nextSettings.value);
			if (typeof nextSettings.value.textScale === 'number') {
				setTextScale(nextSettings.value.textScale);
			}
			if (typeof nextSettings.value.fontFamily === 'string') {
				setAppFontFamily(nextSettings.value.fontFamily);
			}
			if (typeof nextSettings.value.highContrastMode === 'boolean') {
				setHighContrastMode(nextSettings.value.highContrastMode);
			}
		}
		if (nextModels.status === 'fulfilled') models.set(nextModels.value);
	}

	function handleOpenTab(event: Event) {
		const detail = (
			event as CustomEvent<{ chatId?: string; tab?: string; payload?: Record<string, unknown> }>
		).detail;
		if (detail?.tab) {
			requestEchoTabOpen(detail.chatId ?? get(chatId), detail.tab as EchoTabKind, detail.payload);
		}
	}

	function handleChannelInvite() {
		void refreshEchoChannels();
	}

	function handleCodexHash() {
		if (typeof window !== 'undefined' && window.location.hash.startsWith('#codex:')) {
			const target = window.location.hash.slice('#codex:'.length);
			window.echoOpenCodex?.(target);
		}
	}

	onMount(() => {
		const currentUser = get(user);
		if (!currentUser) {
			const redirect = encodeURIComponent(`${get(page).url.pathname}${get(page).url.search}`);
			void goto(`/auth?redirect=${redirect}`);
			return;
		}
		if (currentUser.role !== 'user' && currentUser.role !== 'admin') {
			return;
		}

		const mq = window.matchMedia('(max-width: 767px)');
		const applyMobile = () => mobile.set(mq.matches);
		applyMobile();
		mq.addEventListener?.('change', applyMobile);
		mediaCleanup = () => mq.removeEventListener?.('change', applyMobile);

		const token = localStorage.getItem('token') ?? '';
		void hydrateWorkspaceData(token);
		void refreshEchoLlmCatalog();
		void refreshEchoChannels();

		stopWm = startEchoWmStream(() => get(chatId));
		unsubscribeWm = subscribeEchoWmEvents((frame) => {
			if (frame.type === 'echo_access_updated') {
				const activeToken = localStorage.getItem('token') ?? '';
				void Promise.allSettled([
					getSessionUser(activeToken).then((u) => user.set(u)),
					getBackendConfig().then((c) => c && config.set(c)),
					getModels(activeToken).then((m) => models.set(m)),
					getTools(activeToken).then((t) => tools.set(t))
				]);
			}
		});

		keepAliveTimer = setInterval(() => {
			void checkHealthHead();
		}, SHELL_LIMITS.keepAliveMs);

		window.addEventListener('echo:open-tab', handleOpenTab);
		window.addEventListener('echo:channel-invite', handleChannelInvite);
		window.addEventListener('hashchange', handleCodexHash);
		handleCodexHash();

		return () => {
			window.removeEventListener('echo:open-tab', handleOpenTab);
			window.removeEventListener('echo:channel-invite', handleChannelInvite);
			window.removeEventListener('hashchange', handleCodexHash);
		};
	});

	onDestroy(() => {
		if (keepAliveTimer !== null) clearInterval(keepAliveTimer);
		stopWm?.();
		unsubscribeWm?.();
		mediaCleanup?.();
	});
</script>

{#if isPending}
	<main class="flex min-h-dvh flex-col items-center justify-center gap-3 px-6 text-center">
		<h1 class="text-xl font-semibold text-gray-900 dark:text-gray-100">
			{$i18n.t('echo.shell.auth.pending_title')}
		</h1>
		<p class="max-w-md text-sm text-gray-600 dark:text-gray-400">
			{$i18n.t('echo.shell.auth.pending_body')}
		</p>
	</main>
{:else if $user}
	<div class="flex min-h-dvh flex-col">
		{#each $banners as banner (banner.id)}
			<BannerComponent {banner} />
		{/each}
		<div class="min-h-0 flex-1">
			{@render children()}
		</div>
	</div>
{/if}
