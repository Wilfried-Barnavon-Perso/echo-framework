<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { inboxOpen, inboxUnreadCount } from '$lib/stores/inbox';
	import Icon from '$lib/components/icons/Icon.svelte';
	import InboxBadge from './InboxBadge.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');
</script>

<button
	type="button"
	aria-label={$i18n.t('echo.shell.inbox.title')}
	onclick={() => inboxOpen.update((v) => !v)}
	class="relative inline-flex items-center justify-center rounded-lg p-1.5 text-gray-600 hover:bg-gray-100 hover:text-gray-900 dark:text-gray-300 dark:hover:bg-gray-800 dark:hover:text-white"
>
	<Icon name="inbox" className="size-4" />
	{#if $inboxUnreadCount > 0}
		<span class="pointer-events-none absolute -right-0.5 -top-0.5">
			<InboxBadge count={$inboxUnreadCount} />
		</span>
	{/if}
</button>
