<!-- Copyright (c) 2025-2026 Wilfried BARNAVON | SPDX-License-Identifier: Apache-2.0 | version: 7.0.0.1 -->
<script lang="ts">
	import { onMount } from 'svelte';
	import i18n from '$lib/i18n';
	import { echoActiveModel, getEchoModelBadge } from '$lib/stores/echo';
	import { getEchoToken, postEchoWmRpc } from '$lib/apis/echo';
	import { getUserValvesById } from '$lib/apis/functions';

	const LOCKED_MODEL = 'echo_orchestrator';

	let {
		selectedModels = $bindable<string[]>([LOCKED_MODEL]),
		chatId = '',
		onModelSelect
	}: {
		selectedModels?: string[];
		chatId?: string;
		onModelSelect?: (models: string[]) => void;
	} = $props();

	let mounted = false;
	let currentChatId = '__init__';
	let fetchSeq = 0;
	let cognitiveMode = $state<'AUTO' | 'MANUAL'>('AUTO');

	$effect(() => {
		if (selectedModels.length !== 1 || selectedModels[0] !== LOCKED_MODEL) {
			selectedModels = [LOCKED_MODEL];
			onModelSelect?.([LOCKED_MODEL]);
		}
	});

	export async function refreshCognitiveMode(): Promise<void> {
		const token = getEchoToken();
		if (!token) return;
		try {
			const res = await getUserValvesById(token, LOCKED_MODEL);
			const raw =
				res?.COGNITIVE_MODE ??
				(typeof res?.MODEL_POLICY === 'string' && res.MODEL_POLICY.startsWith('MANUAL')
					? 'MANUAL'
					: 'AUTO');
			cognitiveMode = raw === 'MANUAL' ? 'MANUAL' : 'AUTO';
		} catch {
			cognitiveMode = 'AUTO';
		}
	}

	async function refreshActiveModel(cid: string): Promise<void> {
		const seq = ++fetchSeq;
		if (!cid || cid === '_new' || cid.startsWith('local:')) {
			echoActiveModel.set(null);
			return;
		}
		const token = getEchoToken();
		if (!token) return;
		try {
			const res = await postEchoWmRpc(token, { action: 'get_active_model', chat_id: cid });
			if (seq !== fetchSeq || cid !== currentChatId) return;
			const mk =
				typeof res?.model_key === 'string' && res.model_key.trim() ? res.model_key.trim() : null;
			echoActiveModel.set(mk);
		} catch {
			// Silent when session does not exist yet.
		}
	}

	const normalizedChatId = $derived(chatId && chatId.trim() ? chatId.trim() : '_new');

	$effect(() => {
		if (mounted && normalizedChatId !== currentChatId) {
			currentChatId = normalizedChatId;
			void refreshActiveModel(normalizedChatId);
		}
	});

	onMount(() => {
		mounted = true;
		currentChatId = normalizedChatId;
		void refreshActiveModel(normalizedChatId);
		void refreshCognitiveMode();
	});

	const activeBadge = $derived(getEchoModelBadge($echoActiveModel));
	const cognitiveModeLabel = $derived(
		cognitiveMode === 'MANUAL'
			? $i18n.t('echo.cortex.mode_manual', { defaultValue: 'Manual' })
			: $i18n.t('echo.cortex.mode_auto', { defaultValue: 'Auto' })
	);
	const tooltipText = $derived(
		activeBadge
			? $i18n.t('echo.cortex.tooltip_with_model', {
					mode: cognitiveModeLabel,
					model: $i18n.t(activeBadge.labelKey),
					defaultValue: `Cortex ${cognitiveModeLabel} · ${$i18n.t(activeBadge.labelKey)}`
				})
			: $i18n.t('echo.cortex.tooltip', {
					mode: cognitiveModeLabel,
					defaultValue: `Cortex ${cognitiveModeLabel}`
				})
	);
</script>

<div class="flex min-w-0 max-w-full shrink-0 select-none items-center gap-1" title={tooltipText}>
	<div
		class="inline-flex h-[1.875rem] cursor-default items-center gap-1.5 rounded-xl border border-gray-200/80 bg-gray-100/80 px-2.5 text-gray-900 shadow-2xs transition dark:border-gray-700/80 dark:bg-gray-800/80 dark:text-gray-100"
	>
		<span class="size-2 shrink-0 animate-pulse rounded-full bg-emerald-500"></span>
		<span class="text-xs font-semibold leading-none tracking-wide">Écho</span>
		{#if activeBadge}
			<span
				class="echo-model-active-name border-l border-gray-300/70 pl-1.5 text-[10px] font-medium leading-none text-gray-500 dark:border-gray-600/70 dark:text-gray-400"
			>
				{$i18n.t(activeBadge.labelKey)}
			</span>
		{/if}
	</div>
</div>
