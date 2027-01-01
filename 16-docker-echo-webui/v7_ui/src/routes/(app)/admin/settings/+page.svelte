<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { goto } from '$app/navigation';

	$effect(() => {
		void goto('/admin/settings/general', { replaceState: true });
	});
</script>
