<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { goto } from '$app/navigation';
	import { config, user } from '$lib/stores';
	import CalendarView from '$lib/components/calendar/CalendarView.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');

	const ready = $derived($config !== undefined && $user !== undefined);
	const allowed = $derived(
		Boolean(
			($config?.features as Record<string, unknown> | undefined)?.enable_calendar ??
				($config?.features as Record<string, unknown> | undefined)?.enable_calendars
		) &&
			($user?.role === 'admin' ||
				Boolean(($user?.permissions?.features as Record<string, unknown> | undefined)?.calendar))
	);

	$effect(() => {
		if (ready && !allowed) {
			void goto('/', { replaceState: true });
		}
	});
</script>

{#if !ready}
	<p class="p-8 text-center text-xs text-gray-500">{$i18n.t('echo.common.loading')}</p>
{:else if allowed}
	<CalendarView />
{/if}
