<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import { get, type Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { page } from '$app/stores';
	import { WEBUI_BASE_URL } from '$lib/constants';
	import { config, user } from '$lib/stores';
	import { authorizeLoopbackSession } from '$lib/apis/auths';
	import { isValidSessionUuid, validateLoopbackRedirectUri } from '$lib/utils';
	import Loader from '$lib/components/common/Loader.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	let errorMsg = $state('');
	let authorizing = $state(true);

	onMount(async () => {
		const id = get(page).params.id ?? '';
		if (!isValidSessionUuid(id)) {
			errorMsg = $i18n.t('echo.shell.auth.invalid_session_id');
			authorizing = false;
			return;
		}

		const continuation = `/auth/sessions/${encodeURIComponent(id)}`;
		sessionStorage.setItem('auth:continue', continuation);

		if (!get(user)) {
			const provider = get(page).url.searchParams.get('provider') ?? '';
			const providers = get(config)?.oauth?.providers ?? {};
			if (provider && Object.prototype.hasOwnProperty.call(providers, provider)) {
				window.location.assign(`${WEBUI_BASE_URL}/oauth/${encodeURIComponent(provider)}/login`);
			} else {
				window.location.assign(`/auth?redirect=${encodeURIComponent(continuation)}`);
			}
			return;
		}

		try {
			const token = localStorage.getItem('token') ?? '';
			const result = await authorizeLoopbackSession(id, token);
			const callback = validateLoopbackRedirectUri(result?.redirect_uri);
			if (!callback) {
				errorMsg = $i18n.t('echo.shell.auth.invalid_redirect_uri');
				authorizing = false;
				return;
			}
			sessionStorage.removeItem('auth:continue');
			window.location.assign(callback.href);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : $i18n.t('echo.shell.errors.generic');
			authorizing = false;
		}
	});
</script>

<main class="flex min-h-dvh flex-col items-center justify-center gap-4 px-6 text-center">
	{#if authorizing}
		<Loader label={$i18n.t('echo.shell.auth.authorizing_session')} size="lg" />
	{:else}
		<h1 class="text-lg font-semibold text-gray-900 dark:text-gray-100">
			{$i18n.t('echo.shell.auth.session_error_title')}
		</h1>
		<p class="max-w-md text-sm text-red-600 dark:text-red-400" role="alert">{errorMsg}</p>
		<a
			href="/"
			class="rounded-lg bg-gray-900 px-4 py-2 text-xs font-medium text-white dark:bg-white dark:text-gray-900"
		>
			{$i18n.t('echo.shell.errors.back_home')}
		</a>
	{/if}
</main>
