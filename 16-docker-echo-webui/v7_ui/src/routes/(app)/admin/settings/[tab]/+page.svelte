<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { goto } from '$app/navigation';
	import { page } from '$app/stores';
	import AdminSettings, { ADMIN_SETTINGS_TABS } from '$lib/components/admin/AdminSettings.svelte';

	const rawTab = $derived($page.params.tab ?? 'general');

	$effect(() => {
		if (!(ADMIN_SETTINGS_TABS as readonly string[]).includes(rawTab)) {
			void goto('/admin/settings/general', { replaceState: true });
		}
	});
</script>

<AdminSettings tab={rawTab} />
