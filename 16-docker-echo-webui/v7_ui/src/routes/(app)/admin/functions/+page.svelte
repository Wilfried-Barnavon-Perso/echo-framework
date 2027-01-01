<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import type { EchoHostComponent } from '$lib/stores/echo/hostComponents';
	import Functions from '$lib/components/admin/Functions.svelte';
	import ValvesModal from '$lib/components/common/ValvesModal.svelte';
</script>

<Functions valvesModalComponent={ValvesModal as unknown as EchoHostComponent} />
