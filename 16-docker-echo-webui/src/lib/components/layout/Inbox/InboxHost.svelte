<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	import { inboxOpen } from '$lib/stores/inbox';
	import Drawer from '$lib/components/common/Drawer.svelte';
	import InboxPanel from './InboxPanel.svelte';

	const i18n = getContext<Writable<I18nInstance>>('i18n');
</script>

<Drawer
	bind:show={$inboxOpen}
	side="right"
	closeLabel={$i18n.t('echo.shell.common.dismiss')}
>
	<InboxPanel />
</Drawer>
