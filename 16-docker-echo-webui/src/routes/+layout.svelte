<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import '../app.css';
	import { onDestroy, onMount, setContext, type Snippet } from 'svelte';
	import { get } from 'svelte/store';
	import { Toaster, toast } from 'svelte-sonner';
	import { beforeNavigate, goto } from '$app/navigation';
	import { updated } from '$app/stores';
	import i18n, { initI18n } from '$lib/i18n';
	import { SHELL_LIMITS } from '$lib/constants';
	import { config, isAppReady, tags, theme, user } from '$lib/stores';
	import { getBackendConfig } from '$lib/apis';
	import { getSessionUser } from '$lib/apis/auths';
	import { getAllTags } from '$lib/apis/chats';
	import { updateUserTimezone } from '$lib/apis/users';
	import { refreshChatList } from '$lib/stores/chatList';
	import { subscribeEchoWmEvents } from '$lib/stores/echo';
	import { normalizeTheme, setTheme } from '$lib/utils/theme';

	let { children }: { children: Snippet } = $props();

	setContext('i18n', i18n);

	let swRegistration: ServiceWorkerRegistration | null = null;
	let unsubscribeWm: (() => void) | null = null;
	let ready = $state(false);

	function hideSplashScreen() {
		if (typeof document === 'undefined') return;
		const shownAt = typeof window.__echoSplashShownAt === 'number' ? window.__echoSplashShownAt : Date.now();
		const waitMs = Math.max(0, SHELL_LIMITS.splashMinMs - (Date.now() - shownAt));
		window.setTimeout(() => {
			window.__echoCleanupSplashAudio?.();
			const el = document.getElementById('splash-screen');
			if (!el) return;
			el.classList.add('echo-splash-hidden');
			window.setTimeout(() => el.remove(), 520);
		}, waitMs);
	}

	async function registerServiceWorker() {
		if (typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return;
		try {
			swRegistration = await navigator.serviceWorker.register('/service-worker.js');
		} catch {
			// Ignorer les environnements sans SW (dev HTTP / tests)
		}
	}

	beforeNavigate(({ to }) => {
		if (get(updated) && to?.url?.href) {
			swRegistration?.waiting?.postMessage({ type: 'SKIP_WAITING' });
			window.location.href = to.url.href;
		}
	});

	onMount(async () => {
		setTheme(normalizeTheme(localStorage.getItem('theme')));
		void registerServiceWorker();

		let backendConfig = null;
		try {
			backendConfig = await getBackendConfig();
		} catch {
			backendConfig = null;
		}
		if (backendConfig) {
			config.set(backendConfig);
		}
		initI18n(backendConfig?.default_locale);

		const token = localStorage.getItem('token') ?? '';
		try {
			const session = await getSessionUser(token);
			user.set(session);
			const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
			if (tz && session.token) {
				void updateUserTimezone(session.token, tz).catch(() => {});
			}
		} catch {
			user.set(null);
		}

		unsubscribeWm = subscribeEchoWmEvents((frame) => {
			if (frame.type === 'echo_calendar_alert') {
				const title =
					typeof frame.title === 'string' && frame.title.trim()
						? frame.title
						: get(i18n).t('echo.shell.layout.calendar_alert');
				toast.info(title, {
					action: {
						label: get(i18n).t('echo.shell.common.open'),
						onClick: () => void goto('/calendar')
					}
				});
			} else if (frame.type === 'echo_turn_meta') {
				const subType = String(frame.sub_type ?? '');
				const activeToken = localStorage.getItem('token') ?? '';
				if (subType === 'title') {
					void refreshChatList(activeToken).catch(() => {});
				} else if (subType === 'tags') {
					void getAllTags(activeToken)
						.then((next) => tags.set(next))
						.catch(() => {});
				}
			}
		});

		ready = true;
		isAppReady.set(true);
		hideSplashScreen();
	});

	onDestroy(() => {
		unsubscribeWm?.();
		unsubscribeWm = null;
	});
</script>

<Toaster
	position="top-right"
	theme={$theme === 'light' ? 'light' : $theme === 'system' ? 'system' : 'dark'}
	richColors
/>

{#if ready}
	{@render children()}
{/if}
