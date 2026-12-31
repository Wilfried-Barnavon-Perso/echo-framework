<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { getContext } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as I18nInstance } from 'i18next';
	const i18n = getContext<Writable<I18nInstance>>('i18n');
</script>

<main class="flex min-h-[60dvh] items-center justify-center p-6 text-sm text-gray-500">
	{$i18n.t('echo.shell.layout.shell_ready')}
</main>
