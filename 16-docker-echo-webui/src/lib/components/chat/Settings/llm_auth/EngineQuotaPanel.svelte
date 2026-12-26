<!-- Copyright (c) 2025-2026 Wilfried BARNAVON -->
<!-- SPDX-License-Identifier: Apache-2.0 -->
<!-- version: 6.68.27.1 -->
<script lang="ts">
	import { getContext, onMount } from 'svelte';
	import type { Writable } from 'svelte/store';
	import type { i18n as i18nType } from 'i18next';

	import type {
		EngineQuotaInfo,
		EngineStatusItem,
		LlmQuotaSnapshot
	} from '$lib/apis/echo/llm_auth';
	import { settings } from '$lib/stores';
	import { echoPricingRates, loadEchoPricingRates } from '$lib/stores/echo';
	import { formatUsdAsCurrency } from '$lib/utils/echo/currency';

	const i18n: Writable<i18nType> = getContext('i18n');

	onMount(() => {
		void loadEchoPricingRates();
	});

	export let engine: EngineStatusItem;
	export let fallbackSnapshot: LlmQuotaSnapshot;
	export let isConnected: boolean;

	const formatFractionPercent = (fraction: number | null | undefined): number => {
		if (fraction === null || fraction === undefined || Number.isNaN(fraction)) return 0;
		return Math.max(0, Math.min(100, Math.round(fraction * 100)));
	};

	const getQuotaWindowsSource = (
		targetEngine: EngineStatusItem,
		snapshot: LlmQuotaSnapshot
	): Partial<LlmQuotaSnapshot> => {
		const q = targetEngine.quota as Record<string, any> | null;
		if (
			q &&
			(q.quota_5h_fraction !== undefined ||
				q.quota_weekly_fraction !== undefined ||
				q.credits_val !== undefined ||
				q.quota_fraction !== undefined)
		) {
			return q as Partial<LlmQuotaSnapshot>;
		}
		if (targetEngine.is_instance) return {};
		return snapshot;
	};
</script>

{#if engine.quota_mode === 'windows_5h_weekly'}
	{@const qSrc = getQuotaWindowsSource(engine, fallbackSnapshot)}
	{#if isConnected}
		<div class="flex flex-col gap-2 pt-1">
			{#if qSrc.credits_val && qSrc.credits_val !== '0'}
				<div class="text-[11px] text-gray-500 dark:text-gray-400">
					{$i18n.t('echo.llm_auth.credits')}: {qSrc.credits_val}
				</div>
			{/if}
			<div class="grid grid-cols-1 gap-2 sm:grid-cols-2">
				{#if qSrc.quota_5h_disabled}
					<div class="flex flex-col gap-1 rounded-lg bg-white/70 p-2 dark:bg-black/20">
						<div class="flex items-center justify-between text-[11px]">
							<span class="text-gray-600 dark:text-gray-300">
								{$i18n.t('echo.llm_auth.quota_5h_window')}
							</span>
							<span class="font-medium text-gray-400">{$i18n.t('Disabled')}</span>
						</div>
					</div>
				{:else if qSrc.quota_5h_fraction !== null && qSrc.quota_5h_fraction !== undefined}
					{@const pct5h = formatFractionPercent(qSrc.quota_5h_fraction)}
					<div class="flex flex-col gap-1 rounded-lg bg-white/70 p-2 dark:bg-black/20">
						<div class="flex items-center justify-between text-[11px]">
							<span class="text-gray-600 dark:text-gray-300">
								{$i18n.t('echo.llm_auth.quota_5h_window')}
							</span>
							<span class="font-medium tabular-nums">{pct5h}%</span>
						</div>
						<div class="h-1.5 w-full overflow-hidden rounded-full bg-gray-200 dark:bg-white/10">
							<div
								class="h-full rounded-full bg-blue-500 transition-all"
								style="width: {pct5h}%"
							></div>
						</div>
						<div class="text-[10px] text-gray-400">
							{$i18n.t('Reset')}: {qSrc.quota_5h_reset ?? ''}
						</div>
					</div>
				{/if}

				{#if qSrc.quota_weekly_fraction !== null && qSrc.quota_weekly_fraction !== undefined}
					{@const pctW = formatFractionPercent(qSrc.quota_weekly_fraction)}
					<div class="flex flex-col gap-1 rounded-lg bg-white/70 p-2 dark:bg-black/20">
						<div class="flex items-center justify-between text-[11px]">
							<span class="text-gray-600 dark:text-gray-300">
								{$i18n.t('echo.llm_auth.quota_weekly_window')}
							</span>
							<span class="font-medium tabular-nums">{pctW}%</span>
						</div>
						<div class="h-1.5 w-full overflow-hidden rounded-full bg-gray-200 dark:bg-white/10">
							<div
								class="h-full rounded-full bg-indigo-500 transition-all"
								style="width: {pctW}%"
							></div>
						</div>
						<div class="text-[10px] text-gray-400">
							{$i18n.t('Reset')}: {qSrc.quota_weekly_reset ?? ''}
						</div>
					</div>
				{/if}
			</div>
		</div>
	{/if}
{:else if engine.quota_mode === 'usage_ledger'}
	{@const ledger = (engine.quota as EngineQuotaInfo | null)?.totals}
	{#if ledger}
		<div
			class="flex flex-wrap items-center gap-3 rounded-lg bg-white/70 px-2.5 py-1.5 text-[11px] text-gray-600 dark:bg-black/20 dark:text-gray-300"
		>
			<span>
				{$i18n.t('echo.llm_auth.ledger_requests')}:
				<strong class="tabular-nums">{ledger.requests_count ?? 0}</strong>
			</span>
			<span>
				{$i18n.t('echo.llm_auth.ledger_tokens')}:
				<strong class="tabular-nums">
					{(ledger.input_tokens ?? 0).toLocaleString()} / {(ledger.cached_tokens ?? 0).toLocaleString()} / {(ledger.output_tokens ?? 0).toLocaleString()}
				</strong>
			</span>
			<span>
				{$i18n.t('echo.llm_auth.ledger_cost')}:
				<strong class="tabular-nums">
					{formatUsdAsCurrency(
						Number(ledger.estimated_cost_usd ?? 0),
						$settings?.echoCurrency,
						$echoPricingRates,
						$i18n.language
					)}
				</strong>
			</span>
		</div>
	{/if}
{:else if engine.quota_mode === 'unmetered'}
	<div class="text-[11px] text-gray-500 dark:text-gray-400">
		{$i18n.t('echo.llm_auth.quota_unmetered')}
	</div>
{/if}
